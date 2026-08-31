from __future__ import annotations

from dataclasses import dataclass
import ast
import difflib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time


IGNORED_DIRS = {
    ".git",
    ".venv",
    "__pycache__",
    ".pytest_cache",
    "node_modules",
}
TEXT_SUFFIXES = {
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".java",
    ".go",
    ".rs",
    ".md",
    ".json",
    ".yaml",
    ".yml",
}


@dataclass(frozen=True)
class CodeChunk:
    path: str
    start_line: int
    end_line: int
    symbol: str
    content: str


@dataclass(frozen=True)
class TestRun:
    passed: bool
    return_code: int | None
    output: str
    duration_seconds: float
    timed_out: bool = False


@dataclass(frozen=True)
class PatchChange:
    path: str
    old_text: str
    new_text: str


@dataclass(frozen=True)
class PatchPlan:
    changes: tuple[PatchChange, ...]
    diff: str


def _call_name(node: ast.AST) -> str:
    """Render the stable part of a Python call target."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _call_name(node.value)
        return f"{parent}.{node.attr}" if parent else node.attr
    return "<dynamic-call>"


def find_call_references(
    repo_root: Path,
    terms: list[str] | tuple[str, ...] = (),
    max_results: int = 80,
) -> list[dict]:
    """Extract line-addressable Python call references for diagnostic evidence."""
    normalized_terms = tuple(
        term.strip().lower() for term in terms if term and term.strip()
    )
    references: list[dict] = []

    for path in iter_source_files(repo_root):
        if path.suffix.lower() != ".py":
            continue
        try:
            text = path.read_text(encoding="utf-8")
            tree = ast.parse(text, filename=str(path))
        except (UnicodeDecodeError, SyntaxError):
            continue

        relative = str(path.relative_to(repo_root))

        def visit(node: ast.AST, scope: tuple[str, ...] = ()) -> None:
            next_scope = scope
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                name = getattr(node, "name", "")
                if name:
                    next_scope = (*scope, name)

            if isinstance(node, ast.Call):
                callee = _call_name(node.func)
                caller = ".".join(next_scope) or "module"
                searchable = f"{relative} {caller} {callee}".lower()
                if not normalized_terms or any(term in searchable for term in normalized_terms):
                    generic_penalty = {
                        "get",
                        "set",
                        "list",
                        "dict",
                        "str",
                        "len",
                        "items",
                        "add",
                    }
                    callee_leaf = callee.rsplit(".", 1)[-1].lower()
                    score = sum(
                        5 if term in callee.lower() else 0
                        for term in normalized_terms
                    )
                    score += sum(
                        3 if term in caller.lower() else 0
                        for term in normalized_terms
                    )
                    if callee_leaf in generic_penalty:
                        score -= 2
                    references.append(
                        {
                            "path": relative,
                            "line": getattr(node, "lineno", 1),
                            "caller": caller,
                            "callee": callee,
                            "_score": score,
                        }
                    )

            for child in ast.iter_child_nodes(node):
                visit(child, next_scope)

        visit(tree)

    references.sort(
        key=lambda item: (
            -item["_score"],
            item["path"],
            item["line"],
            item["caller"],
            item["callee"],
        )
    )
    return [{key: value for key, value in item.items() if key != "_score"} for item in references[:max_results]]


def _patch_payload(raw_patch: str) -> dict:
    """Parse JSON returned by the coding model, tolerating markdown fences."""
    text = raw_patch.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        text = "\n".join(lines[1:-1]).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("模型没有返回有效的 JSON 修复建议。")
    try:
        payload = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise ValueError(f"模型修复建议不是有效 JSON：{exc.msg}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("changes"), list):
        raise ValueError("修复建议必须包含 changes 数组。")
    return payload


def build_patch_plan(repo_root: Path, raw_patch: str) -> PatchPlan:
    """Validate model replacements and render a human-reviewable diff."""
    root = repo_root.resolve()
    payload = _patch_payload(raw_patch)
    changes: list[PatchChange] = []
    seen_paths: set[str] = set()
    updated: list[tuple[str, str, str]] = []

    for item in payload["changes"]:
        if not isinstance(item, dict):
            raise ValueError("每个修复项必须是对象。")
        relative = item.get("path")
        old_text = item.get("old_text")
        new_text = item.get("new_text")
        if not all(isinstance(value, str) for value in (relative, old_text, new_text)):
            raise ValueError("修复项必须包含字符串 path、old_text 和 new_text。")
        if not relative or not old_text:
            raise ValueError("path 和 old_text 不能为空。")

        target = (root / relative).resolve()
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise ValueError("修复路径必须位于代码仓库目录内。") from exc
        if target.suffix.lower() not in TEXT_SUFFIXES:
            raise ValueError(f"不允许修改此类文件：{relative}")
        normalized = str(target.relative_to(root))
        if normalized in seen_paths:
            raise ValueError(f"同一个文件不能提交多个替换项：{relative}")
        seen_paths.add(normalized)

        try:
            current = target.read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise ValueError(f"修复目标文件不存在：{relative}") from exc
        except UnicodeDecodeError as exc:
            raise ValueError(f"修复目标文件不是 UTF-8 文本：{relative}") from exc
        if current.count(old_text) != 1:
            raise ValueError(
                f"{relative} 中 old_text 必须恰好出现一次，实际出现 {current.count(old_text)} 次。"
            )

        changed = current.replace(old_text, new_text, 1)
        changes.append(PatchChange(normalized, old_text, new_text))
        updated.append((normalized, current, changed))

    diff_lines: list[str] = []
    for relative, current, changed in updated:
        diff_lines.extend(
            difflib.unified_diff(
                current.splitlines(keepends=True),
                changed.splitlines(keepends=True),
                fromfile=f"a/{relative}",
                tofile=f"b/{relative}",
            )
        )
    return PatchPlan(tuple(changes), "".join(diff_lines))


def apply_patch_plan(repo_root: Path, plan: PatchPlan) -> tuple[str, ...]:
    """Apply a previously reviewed plan only if files are unchanged."""
    root = repo_root.resolve()
    pending: list[tuple[Path, str, str]] = []
    for change in plan.changes:
        target = (root / change.path).resolve()
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise ValueError("修复路径必须位于代码仓库目录内。") from exc
        current = target.read_text(encoding="utf-8")
        if current.count(change.old_text) != 1:
            raise ValueError(f"文件已变化，拒绝应用过期补丁：{change.path}")
        pending.append((target, current, current.replace(change.old_text, change.new_text, 1)))

    written: list[tuple[Path, str]] = []
    try:
        for target, current, changed in pending:
            target.write_text(changed, encoding="utf-8")
            written.append((target, current))
    except OSError as exc:
        for target, original in reversed(written):
            target.write_text(original, encoding="utf-8")
        raise ValueError(f"应用修复补丁失败，已回滚已写入文件：{exc}") from exc
    return tuple(change.path for change in plan.changes)


def rollback_patch_plan(repo_root: Path, plan: PatchPlan) -> tuple[str, ...]:
    """Restore files changed by a plan, refusing to overwrite newer edits."""
    root = repo_root.resolve()
    pending: list[tuple[Path, str, str]] = []
    for change in plan.changes:
        target = (root / change.path).resolve()
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise ValueError("回滚路径必须位于代码仓库目录内。") from exc
        current = target.read_text(encoding="utf-8")
        if current.count(change.new_text) != 1:
            raise ValueError(f"文件已变化，拒绝回滚：{change.path}")
        pending.append((target, current, current.replace(change.new_text, change.old_text, 1)))

    written: list[tuple[Path, str]] = []
    try:
        for target, current, original in pending:
            target.write_text(original, encoding="utf-8")
            written.append((target, current))
    except OSError as exc:
        for target, current in reversed(written):
            target.write_text(current, encoding="utf-8")
        raise ValueError(f"回滚补丁失败，已恢复已写入文件：{exc}") from exc
    return tuple(change.path for change in plan.changes)


def iter_source_files(repo_root: Path):
    """Yield readable source files under repo_root, skipping generated folders."""
    for path in repo_root.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        if any(part in IGNORED_DIRS for part in path.relative_to(repo_root).parts):
            continue
        yield path


def search_code(repo_root: Path, query: str, max_results: int = 8) -> list[dict]:
    """Search source files line-by-line and return small previews."""
    query = query.strip().lower()
    if not query:
        return []

    results: list[dict] = []
    for path in iter_source_files(repo_root):
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue

        lines = text.splitlines()
        hits = [i for i, line in enumerate(lines) if query in line.lower()]
        if not hits:
            continue

        preview_lines: list[str] = []
        for hit in hits[:3]:
            start = max(0, hit - 2)
            end = min(len(lines), hit + 3)
            preview_lines.extend(
                f"{line_number + 1:>4}: {lines[line_number]}"
                for line_number in range(start, end)
            )

        results.append(
            {
                "path": str(path.relative_to(repo_root)),
                "count": len(hits),
                "preview": "\n".join(dict.fromkeys(preview_lines)),
            }
        )
        if len(results) >= max_results:
            break
    return results


def read_file(
    repo_root: Path,
    relative_path: str,
    start_line: int | None = None,
    end_line: int | None = None,
    max_chars: int = 12000,
) -> str:
    """Read a text file only when it stays inside the selected repository."""
    root = repo_root.resolve()
    target = (root / relative_path).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ValueError("禁止读取代码仓库目录之外的文件。") from exc
    if not target.is_file():
        raise FileNotFoundError(f"文件不存在：{relative_path}")
    try:
        text = target.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"文件不是可读取的 UTF-8 文本：{relative_path}") from exc

    if start_line is not None or end_line is not None:
        lines = text.splitlines()
        first = max(1, start_line or 1)
        last = min(len(lines), end_line or len(lines))
        if first > last:
            return ""
        text = "\n".join(lines[first - 1 : last])
    return text[:max_chars]


def _python_symbols(text: str) -> list[tuple[int, int, str]]:
    """Return Python symbol ranges as (start line, end line, qualified name)."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []

    symbols: list[tuple[int, int, str]] = []

    def visit(node: ast.AST, parents: tuple[str, ...] = ()) -> None:
        name = getattr(node, "name", None)
        current = parents
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and name:
            qualified = ".".join((*parents, name))
            start = getattr(node, "lineno", 1)
            end = getattr(node, "end_lineno", start)
            symbols.append((start, end, qualified))
            current = (*parents, name)
        for child in ast.iter_child_nodes(node):
            visit(child, current)

    visit(tree)
    return sorted(symbols)


def _generic_symbols(text: str) -> list[tuple[int, int, str]]:
    """Best-effort symbol extraction for languages other than Python."""
    pattern = re.compile(
        r"^\s*(?:def|class|function|func|fn|public\s+class|public\s+void)\s+([A-Za-z_][A-Za-z0-9_]*)"
    )
    lines = text.splitlines()
    symbols: list[tuple[int, int, str]] = []
    for number, line in enumerate(lines, start=1):
        match = pattern.search(line)
        if match:
            symbols.append((number, number, match.group(1)))
    return symbols


def chunk_file(
    repo_root: Path,
    relative_path: str,
    max_chars: int = 4000,
    overlap_lines: int = 12,
) -> list[dict]:
    """Split a source file into bounded, line-addressable chunks."""
    text = read_file(repo_root, relative_path, max_chars=10_000_000)
    lines = text.splitlines()
    if not lines:
        return []

    symbols = (
        _python_symbols(text)
        if Path(relative_path).suffix.lower() == ".py"
        else _generic_symbols(text)
    )
    chunks: list[dict] = []
    start = 0
    while start < len(lines):
        end = start
        size = 0
        while end < len(lines):
            next_size = size + len(lines[end]) + 1
            if end > start and next_size > max_chars:
                break
            size = next_size
            end += 1

        symbol_names = [
            name
            for symbol_start, symbol_end, name in symbols
            if symbol_start <= end and symbol_end >= start + 1
        ]
        chunks.append(
            {
                "path": relative_path,
                "start_line": start + 1,
                "end_line": end,
                "symbol": ", ".join(symbol_names[:4]) or "文件片段",
                "symbols": symbol_names,
                "content": "\n".join(lines[start:end]),
            }
        )
        if end >= len(lines):
            break
        start = max(start + 1, end - overlap_lines)
    return chunks


def search_chunks(repo_root: Path, query: str, max_results: int = 8) -> list[dict]:
    """Rank bounded code chunks by simple lexical relevance."""
    terms = re.findall(r"[A-Za-z_][A-Za-z0-9_]*|[\u4e00-\u9fff]{2,}", query.lower())
    terms = list(dict.fromkeys(term for term in terms if len(term) > 1))
    if not terms:
        return []

    ranked: list[tuple[int, dict]] = []
    for path in iter_source_files(repo_root):
        relative_path = str(path.relative_to(repo_root))
        for chunk in chunk_file(repo_root, relative_path):
            path_text = relative_path.lower()
            symbol_text = chunk["symbol"].lower()
            content_text = chunk["content"].lower()
            matched_terms = {
                term
                for term in terms
                if term in path_text or term in symbol_text or term in content_text
            }
            score = sum(
                (
                    symbol_text.count(term) * 5
                    + content_text.count(term)
                    + path_text.count(term)
                )
                * (3 if term.isascii() else 1)
                for term in terms
            )
            # A chunk covering several concepts from the issue is usually more
            # useful than a file repeating one common word many times.
            score += len(matched_terms) ** 2 * 20
            if "test" in path_text and not any(term.startswith("test") for term in terms):
                score -= 8
            if score:
                ranked.append((score, chunk))

    ranked.sort(key=lambda item: (-item[0], item[1]["path"], item[1]["start_line"]))
    return [chunk for _, chunk in ranked[:max_results]]


def run_tests(
    repo_root: Path,
    test_path: str | None = None,
    timeout_seconds: int = 30,
) -> TestRun:
    """Run pytest without a shell and return bounded diagnostic output."""
    root = repo_root.resolve()
    if not root.is_dir():
        raise ValueError("测试目录不存在。")

    command = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:faulthandler",
        "-p",
        "no:cacheprovider",
    ]
    if test_path:
        target = (root / test_path).resolve()
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise ValueError("测试路径必须位于代码仓库目录内。") from exc
        command.append(str(target))

    started = time.perf_counter()
    try:
        completed = subprocess.run(
            command,
            cwd=root,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            shell=False,
            stdin=subprocess.DEVNULL,
            env={
                **os.environ,
                "PYTHONIOENCODING": "utf-8",
                "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            },
        )
    except subprocess.TimeoutExpired as exc:
        output = "\n".join(
            part for part in (exc.stdout or "", exc.stderr or "") if part
        )
        return TestRun(
            passed=False,
            return_code=None,
            output=(output + "\n测试运行超时。")[-12000:],
            duration_seconds=time.perf_counter() - started,
            timed_out=True,
        )

    output = "\n".join(
        part for part in (completed.stdout or "", completed.stderr or "") if part
    )
    return TestRun(
        passed=completed.returncode == 0,
        return_code=completed.returncode,
        output=output[-12000:],
        duration_seconds=time.perf_counter() - started,
    )


def list_source_files(repo_root: Path) -> list[str]:
    """Return repository-relative source file paths."""
    return [str(path.relative_to(repo_root)) for path in iter_source_files(repo_root)]
