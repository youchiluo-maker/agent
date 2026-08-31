from pathlib import Path

from swe_agent.benchmark import (
    load_cases,
    materialize_case,
    run_benchmark,
    save_report,
)


PROJECT_ROOT = Path(__file__).parents[1]
BASELINE = PROJECT_ROOT / "sample_repo"
CASES_PATH = PROJECT_ROOT / "benchmarks" / "cases.json"


def test_all_benchmark_mutations_apply_to_clean_baseline(tmp_path: Path) -> None:
    cases = load_cases(CASES_PATH)

    assert len(cases) == 10
    for case in cases:
        destination = tmp_path / case.case_id
        materialize_case(BASELINE, case, destination)
        changed = (destination / case.path).read_text(encoding="utf-8")
        assert case.new_text in changed
        assert case.old_text not in changed


def test_retrieval_benchmark_produces_auditable_metrics(tmp_path: Path) -> None:
    cases = load_cases(CASES_PATH)[:2]
    result = run_benchmark(BASELINE, cases, mode="retrieval")
    paths = save_report(result, tmp_path / "results")

    assert result["metadata"]["baseline_tests_passed"]
    assert result["metadata"]["case_count"] == 2
    assert result["metrics"]["test_reproduction_rate"] == 1.0
    assert result["metrics"]["top3_file_localization_rate"] == 1.0
    assert all(path.exists() for path in paths.values())
    assert (tmp_path / "results" / "latest.md").exists()
