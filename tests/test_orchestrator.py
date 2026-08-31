from pathlib import Path

from swe_agent.orchestrator import (
    DeepSeekAgent,
    MockAgent,
    parse_diagnostic_report,
)


class FakeClient:
    def __init__(self, reply: str):
        self.reply = reply

    def chat(self, messages, model=None):
        return self.reply


def test_parse_diagnostic_report_accepts_strict_json() -> None:
    report = parse_diagnostic_report(
        '{"status":"reproduced","confidence":"high",'
        '"code_facts":["order_system.py:10"],"test_facts":["pytest failed"],'
        '"root_cause":"库存没有扣减", "evidence":["断言失败"],'
        '"impact":["库存不一致"],"verification_steps":["重新运行 pytest"],'
        '"uncertainties":[]}'
    )

    assert report.status == "reproduced"
    assert report.confidence == "high"
    assert report.root_cause == "库存没有扣减"


def test_parse_diagnostic_report_rejects_chat_text() -> None:
    try:
        parse_diagnostic_report("我认为这里可能有问题，请检查一下。")
    except ValueError as exc:
        assert "结构化" in str(exc)
    else:
        raise AssertionError("chat-style output must not be accepted as a diagnosis")


def test_generate_patch_returns_validated_plan(tmp_path: Path) -> None:
    source = tmp_path / "example.py"
    source.write_text("value = 1\n", encoding="utf-8")
    result = MockAgent().run("修复 value", tmp_path)
    reply = (
        '{"changes":[{"path":"example.py","old_text":"value = 1",'
        '"new_text":"value = 2"}]}'
    )

    plan = DeepSeekAgent(FakeClient(reply)).generate_patch(
        issue="修复 value",
        result=result,
        model="fake-model",
        repo_root=tmp_path,
    )

    assert plan.changes[0].path == "example.py"
    assert "+value = 2" in plan.diff
