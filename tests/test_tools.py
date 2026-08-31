from pathlib import Path

from swe_agent.tools import (
    apply_patch_plan,
    build_patch_plan,
    chunk_file,
    find_call_references,
    list_source_files,
    read_file,
    rollback_patch_plan,
    run_tests,
    search_chunks,
    search_code,
)


REPO_ROOT = Path(__file__).parents[1] / "sample_repo"


def test_lists_python_source_files() -> None:
    files = list_source_files(REPO_ROOT)
    assert "calculator.py" in files
    assert "test_calculator.py" in files


def test_search_finds_add_function() -> None:
    matches = search_code(REPO_ROOT, "return a + b")
    assert matches
    assert matches[0]["path"] == "calculator.py"


def test_read_file_cannot_escape_repository() -> None:
    try:
        read_file(REPO_ROOT, "../README.md")
    except ValueError as exc:
        assert "之外" in str(exc)
    else:
        raise AssertionError("read_file should reject paths outside the repository")


def test_read_file_supports_line_ranges() -> None:
    content = read_file(REPO_ROOT, "calculator.py", start_line=1, end_line=2)
    assert "def add" in content
    assert "def multiply" not in content


def test_chunk_file_contains_line_ranges_and_symbols() -> None:
    chunks = chunk_file(REPO_ROOT, "calculator.py", max_chars=60, overlap_lines=0)
    assert chunks
    assert chunks[0]["start_line"] == 1
    assert "add" in chunks[0]["symbol"]


def test_search_chunks_finds_relevant_code() -> None:
    chunks = search_chunks(REPO_ROOT, "add", max_results=2)
    assert chunks
    assert chunks[0]["path"] == "calculator.py"


def test_find_call_references_extracts_inventory_flow() -> None:
    references = find_call_references(REPO_ROOT, ["payment", "inventory", "commit"])

    assert any(
        item["caller"].endswith("complete_payment")
        and item["callee"].endswith("commit")
        for item in references
    )
    assert any(
        item["caller"].endswith("commit")
        and item["callee"].endswith("update_stock")
        for item in references
    )


def test_run_tests_returns_diagnostic_result() -> None:
    result = run_tests(REPO_ROOT, "test_calculator.py", timeout_seconds=10)
    assert result.passed
    assert "passed" in result.output


def test_build_patch_plan_renders_safe_diff() -> None:
    raw = (
        '{"changes":[{"path":"calculator.py",'
        '"old_text":"return a + b", "new_text":"return b + a"}]}'
    )
    plan = build_patch_plan(REPO_ROOT, raw)

    assert plan.changes[0].path == "calculator.py"
    assert "-    return a + b" in plan.diff
    assert "+    return b + a" in plan.diff


def test_apply_patch_plan_rejects_changed_file(tmp_path) -> None:
    target = tmp_path / "example.py"
    target.write_text("value = 1\n", encoding="utf-8")
    plan = build_patch_plan(
        tmp_path,
        '{"changes":[{"path":"example.py","old_text":"value = 1",'
        '"new_text":"value = 2"}]}',
    )
    target.write_text("value = 99\n", encoding="utf-8")

    try:
        apply_patch_plan(tmp_path, plan)
    except ValueError as exc:
        assert "过期补丁" in str(exc)
    else:
        raise AssertionError("changed files must reject stale patch plans")


def test_rollback_patch_plan_restores_original_file(tmp_path) -> None:
    target = tmp_path / "example.py"
    target.write_text("value = 1\n", encoding="utf-8")
    plan = build_patch_plan(
        tmp_path,
        '{"changes":[{"path":"example.py","old_text":"value = 1",'
        '"new_text":"value = 2"}]}',
    )
    apply_patch_plan(tmp_path, plan)

    assert rollback_patch_plan(tmp_path, plan) == ("example.py",)
    assert target.read_text(encoding="utf-8") == "value = 1\n"
