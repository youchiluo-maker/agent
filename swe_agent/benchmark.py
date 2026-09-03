from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
import csv
import hashlib
import json
import math
from pathlib import Path
import platform
import shutil
import tempfile
import time
from typing import Any

from .orchestrator import DeepSeekAgent, MockAgent, build_local_diagnostic_report
from .tools import apply_patch_plan, iter_source_files, run_tests


@dataclass(frozen=True)
class BenchmarkCase:
    case_id: str
    issue: str
    path: str
    old_text: str
    new_text: str
    expected_files: tuple[str, ...]
    expected_symbols: tuple[str, ...]
    root_cause_term_groups: tuple[tuple[str, ...], ...]


@dataclass
class CaseResult:
    case_id: str
    top1_file_hit: bool
    top3_file_hit: bool
    file_rank: int | None
    top1_symbol_hit: bool
    top3_symbol_hit: bool
    symbol_rank: int | None
    test_reproduced: bool
    analysis_seconds: float
    total_seconds: float
    structured_report_valid: bool | None = None
    diagnosis_status_correct: bool | None = None
    root_cause_keyword_hit: bool | None = None
    context_ratio: float | None = None
    patch_plan_valid: bool | None = None
    patch_touched_expected_file: bool | None = None
    patch_tests_passed: bool | None = None
    patch_seconds: float | None = None
    error: str | None = None


def load_cases(path: Path) -> list[BenchmarkCase]:
    """Load and validate the labelled fault-injection cases."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, list) or not payload:
        raise ValueError("评测集必须是非空 JSON 数组。")

    cases: list[BenchmarkCase] = []
    seen: set[str] = set()
    for item in payload:
        if not isinstance(item, dict):
            raise ValueError("每个评测案例必须是 JSON 对象。")
        case_id = item.get("case_id")
        if not isinstance(case_id, str) or not case_id or case_id in seen:
            raise ValueError("case_id 必须是唯一的非空字符串。")
        seen.add(case_id)
        cases.append(
            BenchmarkCase(
                case_id=case_id,
                issue=_required_string(item, "issue", case_id),
                path=_required_string(item, "path", case_id),
                old_text=_required_string(item, "old_text", case_id),
                new_text=_required_string(item, "new_text", case_id),
                expected_files=_string_tuple(item, "expected_files", case_id),
                expected_symbols=_string_tuple(item, "expected_symbols", case_id),
                root_cause_term_groups=_term_groups(item, case_id),
            )
        )
    return cases


def _required_string(item: dict, key: str, case_id: str) -> str:
    value = item.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"案例 {case_id} 的 {key} 必须是非空字符串。")
    return value


def _string_tuple(item: dict, key: str, case_id: str) -> tuple[str, ...]:
    value = item.get(key)
    if not isinstance(value, list) or not value or not all(isinstance(x, str) and x for x in value):
        raise ValueError(f"案例 {case_id} 的 {key} 必须是非空字符串数组。")
    return tuple(value)


def _term_groups(item: dict, case_id: str) -> tuple[tuple[str, ...], ...]:
    groups = item.get("root_cause_term_groups")
    if not isinstance(groups, list) or not groups:
        raise ValueError(f"案例 {case_id} 缺少 root_cause_term_groups。")
    parsed: list[tuple[str, ...]] = []
    for group in groups:
        if not isinstance(group, list) or not group or not all(
            isinstance(term, str) and term for term in group
        ):
            raise ValueError(f"案例 {case_id} 的根因关键词组格式错误。")
        parsed.append(tuple(group))
    return tuple(parsed)


def materialize_case(baseline: Path, case: BenchmarkCase, destination: Path) -> None:
    """Copy the clean baseline and apply one exact, labelled mutation."""
    shutil.copytree(
        baseline,
        destination,
        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc"),
    )
    root = destination.resolve()
    target = (root / case.path).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"案例 {case.case_id} 的变异路径越界。") from exc
    current = target.read_text(encoding="utf-8")
    occurrences = current.count(case.old_text)
    if occurrences != 1:
        raise ValueError(
            f"案例 {case.case_id} 的 old_text 应出现 1 次，实际出现 {occurrences} 次。"
        )
    target.write_text(current.replace(case.old_text, case.new_text, 1), encoding="utf-8")


def _rank_file(paths: list[str], expected: tuple[str, ...]) -> int | None:
    normalized = {Path(path).as_posix().lower() for path in expected}
    for index, path in enumerate(paths, start=1):
        if Path(path).as_posix().lower() in normalized:
            return index
    return None


def _rank_symbol(chunks: list[dict], case: BenchmarkCase) -> int | None:
    expected_files = {Path(path).as_posix().lower() for path in case.expected_files}
    expected_symbols = tuple(symbol.lower() for symbol in case.expected_symbols)
    for index, chunk in enumerate(chunks, start=1):
        path = Path(chunk["path"]).as_posix().lower()
        symbols = " ".join(chunk.get("symbols") or [chunk.get("symbol", "")]).lower()
        if path in expected_files and any(
            symbol in symbols for symbol in expected_symbols
        ):
            return index
    return None


def _root_cause_hit(report: Any, case: BenchmarkCase) -> bool:
    text = "\n".join(
        [
            report.root_cause,
            *report.code_facts,
            *report.test_facts,
            *report.evidence,
            *report.impact,
        ]
    ).lower()
    return all(any(term.lower() in text for term in group) for group in case.root_cause_term_groups)


def _source_chars(repo_root: Path) -> int:
    total = 0
    for path in iter_source_files(repo_root):
        try:
            total += len(path.read_text(encoding="utf-8"))
        except UnicodeDecodeError:
            continue
    return total


def baseline_fingerprint(repo_root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(iter_source_files(repo_root), key=lambda item: str(item)):
        digest.update(str(path.relative_to(repo_root)).encode("utf-8"))
        digest.update(path.read_bytes())
    return digest.hexdigest()


def run_benchmark(
    baseline: Path,
    cases: list[BenchmarkCase],
    mode: str = "retrieval",
    client: Any | None = None,
    model: str | None = None,
    retrieval_strategy: str = "hybrid",
) -> dict:
    """Run isolated fault-injection experiments and return raw, auditable data."""
    if mode not in {"retrieval", "analysis", "full"}:
        raise ValueError("mode 必须是 retrieval、analysis 或 full。")
    if mode != "retrieval" and (client is None or not model):
        raise ValueError("analysis/full 模式必须提供模型客户端和 model。")
    if retrieval_strategy not in {"legacy", "hybrid"}:
        raise ValueError("retrieval_strategy 必须是 legacy 或 hybrid。")

    baseline = baseline.resolve()
    baseline_test = run_tests(baseline)
    if not baseline_test.passed:
        raise ValueError("干净基线测试未通过，拒绝生成无效评测数据。")

    case_results: list[CaseResult] = []
    for case in cases:
        with tempfile.TemporaryDirectory(prefix=f"swe-agent-{case.case_id}-") as temp_dir:
            case_root = Path(temp_dir) / "repo"
            materialize_case(baseline, case, case_root)
            source_chars = _source_chars(case_root)

            started = time.perf_counter()
            test_result = run_tests(case_root)
            local_result = MockAgent().run(
                case.issue,
                case_root,
                test_result=test_result,
                retrieval_strategy=retrieval_strategy,
            )
            local_result.report = build_local_diagnostic_report(local_result)
            analysis_result = local_result
            analysis_error: str | None = None
            analysis_seconds = time.perf_counter() - started

            if mode != "retrieval":
                analysis_started = time.perf_counter()
                try:
                    analysis_result = DeepSeekAgent(client).run(case.issue, case_root, model)
                except Exception as exc:  # Benchmark must record failures and continue.
                    analysis_error = f"{type(exc).__name__}: {exc}"
                analysis_seconds = time.perf_counter() - analysis_started

            file_rank = _rank_file(
                [item["path"] for item in local_result.matches], case.expected_files
            )
            symbol_rank = _rank_symbol(local_result.chunks, case)
            test_result = local_result.test_result
            test_reproduced = bool(
                test_result
                and not test_result.passed
                and not test_result.timed_out
                and test_result.return_code not in {None, 5}
            )

            structured_valid: bool | None = False if mode != "retrieval" else None
            status_correct: bool | None = False if mode != "retrieval" else None
            keyword_hit: bool | None = False if mode != "retrieval" else None
            context_ratio: float | None = None
            if mode != "retrieval" and analysis_error is None:
                structured_valid = analysis_result.report_source == "model"
                status_correct = bool(
                    analysis_result.report
                    and analysis_result.report.status == "reproduced"
                )
                keyword_hit = bool(
                    analysis_result.report
                    and _root_cause_hit(analysis_result.report, case)
                )
                if source_chars:
                    context_ratio = analysis_result.model_code_context_chars / source_chars

            patch_valid: bool | None = None
            patch_expected: bool | None = None
            patch_passed: bool | None = None
            patch_seconds: float | None = None
            patch_error: str | None = None
            if mode == "full" and analysis_error is None:
                patch_started = time.perf_counter()
                try:
                    plan = DeepSeekAgent(client).generate_patch(
                        issue=case.issue,
                        result=analysis_result,
                        model=model,
                        repo_root=case_root,
                    )
                    patch_valid = True
                    expected_files = {
                        Path(path).as_posix().lower() for path in case.expected_files
                    }
                    patch_expected = any(
                        Path(change.path).as_posix().lower() in expected_files
                        for change in plan.changes
                    )
                    apply_patch_plan(case_root, plan)
                    patch_passed = run_tests(case_root).passed
                except Exception as exc:  # Keep the remaining cases measurable.
                    patch_valid = False
                    patch_expected = False
                    patch_passed = False
                    patch_error = f"{type(exc).__name__}: {exc}"
                patch_seconds = time.perf_counter() - patch_started

            errors = [error for error in (analysis_error, patch_error) if error]
            case_results.append(
                CaseResult(
                    case_id=case.case_id,
                    top1_file_hit=file_rank == 1,
                    top3_file_hit=file_rank is not None and file_rank <= 3,
                    file_rank=file_rank,
                    top1_symbol_hit=symbol_rank == 1,
                    top3_symbol_hit=symbol_rank is not None and symbol_rank <= 3,
                    symbol_rank=symbol_rank,
                    test_reproduced=test_reproduced,
                    analysis_seconds=analysis_seconds,
                    total_seconds=time.perf_counter() - started,
                    structured_report_valid=structured_valid,
                    diagnosis_status_correct=status_correct,
                    root_cause_keyword_hit=keyword_hit,
                    context_ratio=context_ratio,
                    patch_plan_valid=patch_valid,
                    patch_touched_expected_file=patch_expected,
                    patch_tests_passed=patch_passed,
                    patch_seconds=patch_seconds,
                    error=" | ".join(errors) or None,
                )
            )

    return {
        "metadata": {
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "mode": mode,
            "model": model if mode != "retrieval" else None,
            "retrieval_strategy": retrieval_strategy,
            "python": platform.python_version(),
            "baseline": baseline.name,
            "baseline_sha256": baseline_fingerprint(baseline),
            "baseline_tests_passed": baseline_test.passed,
            "case_count": len(case_results),
        },
        "metrics": summarize_results(case_results, mode),
        "cases": [asdict(result) for result in case_results],
    }


def _rate(results: list[CaseResult], attribute: str) -> float | None:
    values = [getattr(result, attribute) for result in results]
    measured = [value for value in values if value is not None]
    if not measured:
        return None
    return sum(bool(value) for value in measured) / len(measured)


def _average(values: list[float | None]) -> float | None:
    measured = [value for value in values if value is not None]
    return sum(measured) / len(measured) if measured else None


def _p95(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * 0.95) - 1)]


def summarize_results(results: list[CaseResult], mode: str) -> dict:
    metrics: dict[str, int | float | None] = {
        "case_count": len(results),
        "top1_file_localization_rate": _rate(results, "top1_file_hit"),
        "top3_file_localization_rate": _rate(results, "top3_file_hit"),
        "top1_symbol_localization_rate": _rate(results, "top1_symbol_hit"),
        "top3_symbol_localization_rate": _rate(results, "top3_symbol_hit"),
        "test_reproduction_rate": _rate(results, "test_reproduced"),
        "mean_analysis_seconds": _average([result.analysis_seconds for result in results]),
        "p95_analysis_seconds": _p95([result.analysis_seconds for result in results]),
        "error_rate": sum(result.error is not None for result in results) / len(results)
        if results
        else None,
    }
    if mode != "retrieval":
        metrics.update(
            {
                "structured_report_valid_rate": _rate(results, "structured_report_valid"),
                "diagnosis_status_accuracy": _rate(results, "diagnosis_status_correct"),
                "root_cause_keyword_hit_rate": _rate(results, "root_cause_keyword_hit"),
                "mean_code_context_ratio": _average(
                    [result.context_ratio for result in results]
                ),
            }
        )
    if mode == "full":
        metrics.update(
            {
                "valid_patch_plan_rate": _rate(results, "patch_plan_valid"),
                "expected_file_patch_rate": _rate(
                    results, "patch_touched_expected_file"
                ),
                "patch_test_pass_rate": _rate(results, "patch_tests_passed"),
                "mean_patch_seconds": _average(
                    [result.patch_seconds for result in results]
                ),
            }
        )
    return metrics


def save_report(run: dict, output_dir: Path) -> dict[str, Path]:
    """Persist JSON, CSV and Markdown reports from the same raw measurements."""
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    stem = f"benchmark-{run['metadata']['mode']}-{stamp}"
    json_path = output_dir / f"{stem}.json"
    csv_path = output_dir / f"{stem}.csv"
    markdown_path = output_dir / f"{stem}.md"

    json_path.write_text(
        json.dumps(run, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    cases = run["cases"]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(CaseResult.__dataclass_fields__))
        writer.writeheader()
        writer.writerows(cases)
    markdown_path.write_text(_markdown_report(run), encoding="utf-8")
    (output_dir / "latest.json").write_text(
        json.dumps(run, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (output_dir / "latest.md").write_text(_markdown_report(run), encoding="utf-8")
    return {"json": json_path, "csv": csv_path, "markdown": markdown_path}


def _display_metric(value: int | float | None, key: str) -> str:
    if value is None:
        return "N/A"
    if key.endswith("_rate") or key.endswith("_accuracy") or key.endswith("_ratio"):
        return f"{value:.1%}"
    if key.endswith("_seconds"):
        return f"{value:.2f} s"
    return str(value)


def _markdown_report(run: dict) -> str:
    metadata = run["metadata"]
    lines = [
        "# SWE Agent Benchmark Report",
        "",
        "> Metrics are generated from labelled fault-injection cases. Each case runs in an isolated temporary copy of the clean baseline.",
        "",
        f"- Created: {metadata['created_at']}",
        f"- Mode: `{metadata['mode']}`",
        f"- Model: `{metadata['model'] or 'N/A'}`",
        f"- Retrieval: `{metadata.get('retrieval_strategy', 'legacy')}`",
        f"- Cases: {metadata['case_count']}",
        f"- Baseline SHA-256: `{metadata['baseline_sha256']}`",
        "",
        "## Aggregate Metrics",
        "",
        "| Metric | Result |",
        "|---|---:|",
    ]
    for key, value in run["metrics"].items():
        lines.append(f"| `{key}` | {_display_metric(value, key)} |")
    lines.extend(
        [
            "",
            "## Case Results",
            "",
            "| Case | File Top-3 | Symbol Top-3 | Reproduced | Structured | Root Cause | Patch Passed | Error |",
            "|---|---:|---:|---:|---:|---:|---:|---|",
        ]
    )
    for case in run["cases"]:
        cell = lambda value: "N/A" if value is None else ("Yes" if value else "No")
        error = (case["error"] or "").replace("|", "/").replace("\n", " ")
        lines.append(
            f"| `{case['case_id']}` | {cell(case['top3_file_hit'])} | "
            f"{cell(case['top3_symbol_hit'])} | {cell(case['test_reproduced'])} | "
            f"{cell(case['structured_report_valid'])} | "
            f"{cell(case['root_cause_keyword_hit'])} | "
            f"{cell(case['patch_tests_passed'])} | {error} |"
        )
    lines.extend(
        [
            "",
            "## Interpretation",
            "",
            "- Retrieval metrics measure whether the labelled file or symbol appears in the ranked candidates.",
            "- Root-cause keyword hit is an automatic label check, not a substitute for human semantic review.",
            "- Patch success requires the complete baseline test suite to pass after applying the generated patch.",
            "- Results apply only to this benchmark version, baseline fingerprint and model configuration.",
            "",
        ]
    )
    return "\n".join(lines)
