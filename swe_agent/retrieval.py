from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
import math
from pathlib import Path
import re
from typing import Iterable

from .tools import chunk_file, find_call_references, iter_source_files, search_chunks, search_code


ALIASES: dict[str, tuple[str, ...]] = {
    "加法": ("add",),
    "乘法": ("multiply",),
    "测试": ("test", "pytest"),
    "报错": ("error", "exception", "failed"),
    "订单": ("order",),
    "支付": ("payment", "paid"),
    "库存": ("inventory", "stock"),
    "扣减": ("commit", "decrease", "deduct"),
    "完成": ("complete",),
    "成功": ("succeeded", "success"),
    "取消": ("cancel", "release"),
    "折扣": ("discount",),
    "运费": ("shipping", "shipping_fee"),
    "总价": ("total", "amount"),
}

STOP_WORDS = {
    "a",
    "an",
    "and",
    "are",
    "for",
    "has",
    "in",
    "is",
    "it",
    "of",
    "the",
    "to",
    "bug",
    "explain",
    "how",
    "instead",
    "locate",
    "returns",
    "verify",
    "请",
    "帮我",
    "找出",
    "可能",
    "问题",
    "请问",
    "如何",
    "这个",
    "说明",
    "定位",
}


@dataclass(frozen=True)
class QueryProfile:
    intent: str
    risk: str
    terms: tuple[str, ...]
    rewrites: tuple[str, ...]


@dataclass(frozen=True)
class RetrievalResult:
    profile: QueryProfile
    chunks: tuple[dict, ...]
    matches: tuple[dict, ...]
    call_references: tuple[dict, ...]
    channels: tuple[str, ...]


def _identifier_tokens(value: str) -> list[str]:
    value = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", value)
    raw = re.findall(r"[A-Za-z_][A-Za-z0-9_]*|[\u4e00-\u9fff]{2,}", value.lower())
    tokens: list[str] = []
    for token in raw:
        tokens.append(token)
        if "_" in token:
            tokens.extend(part for part in token.split("_") if len(part) > 1)
    return tokens


def rewrite_query(issue: str, test_output: str = "") -> QueryProfile:
    """Build deterministic retrieval queries from an issue and optional pytest evidence."""
    issue_tokens = _identifier_tokens(issue)
    expanded = [alias for key, aliases in ALIASES.items() if key in issue for alias in aliases]

    evidence_tokens: list[str] = []
    for match in re.finditer(
        r"(?:FAILED\s+)?([^\s:]+\.py)(?:::\w+|:(\d+))?", test_output, flags=re.I
    ):
        evidence_tokens.extend(_identifier_tokens(Path(match.group(1)).stem))
    evidence_tokens.extend(
        token
        for token in re.findall(r"(?:test_|def\s+)([A-Za-z_][A-Za-z0-9_]*)", test_output)
    )

    terms = [
        token
        for token in (*expanded, *issue_tokens, *evidence_tokens)
        if len(token) > 1 and token not in STOP_WORDS
    ]
    terms = list(dict.fromkeys(terms))[:24]

    lowered = issue.lower()
    if any(word in lowered for word in ("bug", "error", "failed", "失败", "报错", "异常")):
        intent = "failure_diagnosis"
    elif any(word in lowered for word in ("修复", "fix", "修改")):
        intent = "bug_fix"
    elif any(word in lowered for word in ("实现", "新增", "feature", "add support")):
        intent = "feature_change"
    else:
        intent = "code_investigation"
    risk = "high" if any(word in lowered for word in ("支付", "库存", "权限", "security", "delete")) else "normal"

    rewrites = [issue.strip()]
    if expanded:
        rewrites.append(" ".join(expanded))
    if evidence_tokens:
        rewrites.append(" ".join(dict.fromkeys(evidence_tokens)))
    rewrites.append(" ".join(terms))
    return QueryProfile(intent, risk, tuple(terms), tuple(dict.fromkeys(filter(None, rewrites))))


def _chunk_key(chunk: dict) -> tuple[str, int, int]:
    return (chunk["path"], int(chunk["start_line"]), int(chunk["end_line"]))


def _all_chunks(repo_root: Path) -> list[dict]:
    chunks: list[dict] = []
    for path in iter_source_files(repo_root):
        relative = str(path.relative_to(repo_root))
        chunks.extend(chunk_file(repo_root, relative))
    return chunks


def _bm25_rank(chunks: list[dict], terms: tuple[str, ...]) -> list[tuple[tuple[str, int, int], float]]:
    if not chunks or not terms:
        return []
    documents = [
        _identifier_tokens(f"{chunk['path']} {chunk['symbol']} {chunk['content']}")
        for chunk in chunks
    ]
    document_frequency = Counter()
    for tokens in documents:
        document_frequency.update(set(tokens))
    average_length = sum(len(tokens) for tokens in documents) / len(documents)
    ranked: list[tuple[tuple[str, int, int], float]] = []
    for chunk, tokens in zip(chunks, documents):
        frequencies = Counter(tokens)
        score = 0.0
        for term in terms:
            frequency = frequencies.get(term, 0)
            if not frequency:
                continue
            df = document_frequency.get(term, 0)
            inverse_frequency = math.log(1 + (len(documents) - df + 0.5) / (df + 0.5))
            denominator = frequency + 1.5 * (1 - 0.75 + 0.75 * len(tokens) / max(average_length, 1))
            score += inverse_frequency * frequency * 2.5 / denominator
        if score:
            ranked.append((_chunk_key(chunk), score))
    return sorted(ranked, key=lambda item: (-item[1], item[0]))


def _lexical_rank(repo_root: Path, profile: QueryProfile) -> list[tuple[tuple[str, int, int], float]]:
    seen: dict[tuple[str, int, int], float] = {}
    for query_index, query in enumerate(profile.rewrites):
        for rank, chunk in enumerate(search_chunks(repo_root, query, max_results=40), start=1):
            key = _chunk_key(chunk)
            score = 1 / (rank + query_index + 1)
            seen[key] = max(seen.get(key, 0.0), score)
    return sorted(seen.items(), key=lambda item: (-item[1], item[0]))


def _test_rank(chunks: list[dict], test_output: str) -> list[tuple[tuple[str, int, int], float]]:
    if not test_output:
        return []
    locations: list[tuple[str, int | None]] = []
    for match in re.finditer(r"([^\s:]+\.py)(?::(\d+))?", test_output, flags=re.I):
        locations.append((Path(match.group(1)).name.lower(), int(match.group(2)) if match.group(2) else None))
    ranked: list[tuple[tuple[str, int, int], float]] = []
    for chunk in chunks:
        score = 0.0
        path_name = Path(chunk["path"]).name.lower()
        for expected_name, line in locations:
            if path_name != expected_name:
                continue
            score += 5.0
            if line and chunk["start_line"] <= line <= chunk["end_line"]:
                score += 10.0
        if score:
            ranked.append((_chunk_key(chunk), score))
    return sorted(ranked, key=lambda item: (-item[1], item[0]))


def _graph_rank(
    chunks: list[dict], references: Iterable[dict], terms: tuple[str, ...]
) -> list[tuple[tuple[str, int, int], float]]:
    scores: dict[tuple[str, int, int], float] = defaultdict(float)
    for reference in references:
        searchable = f"{reference['caller']} {reference['callee']}".lower()
        overlap = sum(term in searchable for term in terms)
        if not overlap:
            continue
        for chunk in chunks:
            if chunk["path"] != reference["path"]:
                continue
            symbols = " ".join(chunk.get("symbols") or [chunk.get("symbol", "")]).lower()
            if reference["caller"].lower() in symbols:
                scores[_chunk_key(chunk)] += 4.0 + overlap
            elif chunk["start_line"] <= reference["line"] <= chunk["end_line"]:
                scores[_chunk_key(chunk)] += 2.0 + overlap
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


def _rrf(
    rankings: list[tuple[str, list[tuple[tuple[str, int, int], float]], float]]
) -> tuple[dict[tuple[str, int, int], float], dict[tuple[str, int, int], list[str]]]:
    scores: dict[tuple[str, int, int], float] = defaultdict(float)
    channels: dict[tuple[str, int, int], list[str]] = defaultdict(list)
    for channel, ranking, weight in rankings:
        for rank, (key, _raw_score) in enumerate(ranking, start=1):
            scores[key] += weight / (60 + rank)
            channels[key].append(channel)
    return scores, channels


def _matches_from_chunks(chunks: list[dict], terms: tuple[str, ...]) -> tuple[dict, ...]:
    grouped: dict[str, list[dict]] = defaultdict(list)
    for chunk in chunks:
        grouped[chunk["path"]].append(chunk)
    matches: list[dict] = []
    for path, candidates in grouped.items():
        text = "\n".join(candidate["content"] for candidate in candidates)
        count = sum(text.lower().count(term) for term in terms)
        preview_chunk = candidates[0]
        preview_lines = preview_chunk["content"].splitlines()[:18]
        preview = "\n".join(
            f"{preview_chunk['start_line'] + index:>4}: {line}"
            for index, line in enumerate(preview_lines)
        )
        matches.append({"path": path, "count": max(1, count), "preview": preview})
    return tuple(matches)


def hybrid_retrieve(
    repo_root: Path,
    issue: str,
    *,
    test_output: str = "",
    max_results: int = 8,
) -> RetrievalResult:
    """Fuse lexical, BM25, call-graph and pytest evidence into ranked code chunks."""
    profile = rewrite_query(issue, test_output)
    chunks = _all_chunks(repo_root)
    references = find_call_references(repo_root, list(profile.terms), max_results=160)
    rankings = [
        ("lexical", _lexical_rank(repo_root, profile), 1.0),
        ("bm25", _bm25_rank(chunks, profile.terms), 1.25),
        ("call_graph", _graph_rank(chunks, references, profile.terms), 1.1),
        # Pytest locations are strong evidence, but they usually identify the
        # observing test rather than the implementation that should be fixed.
        ("pytest", _test_rank(chunks, test_output), 0.45),
    ]
    scores, evidence_channels = _rrf(rankings)
    by_key = {_chunk_key(chunk): dict(chunk) for chunk in chunks}
    issue_terms = set(_identifier_tokens(issue))
    issue_mentions_test = any(term.startswith("test") or term == "pytest" for term in issue_terms)
    for key, score in list(scores.items()):
        chunk = by_key[key]
        symbol_text = " ".join(chunk.get("symbols") or [chunk.get("symbol", "")]).lower()
        exact_symbol_hits = sum(term in symbol_text for term in profile.terms)
        scores[key] = score + exact_symbol_hits * 0.012
        if "test" in Path(chunk["path"]).name.lower() and not issue_mentions_test:
            scores[key] *= 0.42
    ordered_keys = sorted(scores, key=lambda key: (-scores[key], key))[:max_results]
    ranked_chunks: list[dict] = []
    for key in ordered_keys:
        chunk = by_key[key]
        chunk["retrieval_score"] = round(scores[key], 6)
        chunk["retrieval_channels"] = evidence_channels[key]
        ranked_chunks.append(chunk)
    channels = tuple(channel for channel, ranking, _weight in rankings if ranking)
    stable_file_matches = list(legacy_retrieve(repo_root, issue, max_results=max_results).matches)
    seen_files = {match["path"] for match in stable_file_matches}
    stable_file_matches.extend(
        match
        for match in _matches_from_chunks(ranked_chunks, profile.terms)
        if match["path"] not in seen_files
    )
    return RetrievalResult(
        profile=profile,
        chunks=tuple(ranked_chunks),
        matches=tuple(stable_file_matches),
        call_references=tuple(references),
        channels=channels,
    )


def legacy_retrieve(
    repo_root: Path,
    issue: str,
    *,
    max_results: int = 8,
) -> RetrievalResult:
    """Preserve the original lexical retriever as an explicit A/B baseline."""
    profile = rewrite_query(issue)
    terms = profile.terms[:6]
    matches: list[dict] = []
    for term in terms:
        for match in search_code(repo_root, term):
            if not any(item["path"] == match["path"] for item in matches):
                matches.append(match)
    chunks = search_chunks(repo_root, " ".join(terms), max_results=max_results)
    references = find_call_references(repo_root, list(terms))
    return RetrievalResult(
        profile=profile,
        chunks=tuple(chunks),
        matches=tuple(matches),
        call_references=tuple(references),
        channels=("legacy_lexical",),
    )
