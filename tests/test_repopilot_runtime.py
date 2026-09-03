from pathlib import Path

from swe_agent.retrieval import hybrid_retrieve, rewrite_query
from swe_agent.runtime import AuditStore
from swe_agent.service import RepoPilotService


REPO_ROOT = Path(__file__).parents[1] / "sample_repo"


def test_query_rewrite_expands_business_terms() -> None:
    profile = rewrite_query("支付成功后库存没有扣减，请定位问题")

    assert profile.intent == "code_investigation"
    assert profile.risk == "high"
    assert {"payment", "inventory", "commit"}.issubset(profile.terms)
    assert len(profile.rewrites) >= 2


def test_hybrid_retrieval_fuses_multiple_channels() -> None:
    result = hybrid_retrieve(
        REPO_ROOT,
        "支付成功后库存没有扣减，请定位 complete_payment 中的 commit 问题",
        test_output=(
            "FAILED test_order_system.py::test_successful_payment_commits_inventory\n"
            "test_order_system.py:21: AssertionError"
        ),
    )

    assert {"lexical", "bm25", "call_graph", "pytest"}.issubset(result.channels)
    assert result.chunks
    assert any(
        chunk["path"] == "order_system.py"
        and "OrderService.complete_payment" in chunk["symbol"]
        for chunk in result.chunks[:3]
    )
    assert all("retrieval_score" in chunk for chunk in result.chunks)


def test_service_persists_run_trace_and_feedback() -> None:
    store = AuditStore(":memory:")
    service = RepoPilotService(store)

    result = service.analyze(
        "支付成功后库存没有扣减，请定位问题",
        REPO_ROOT,
        retrieval_strategy="hybrid",
    )

    record = store.get_run(result.run_id)
    assert record is not None
    assert record.intent == result.intent
    assert record.retrieval_strategy == "hybrid"
    assert {node["node"] for node in record.trace} >= {
        "pytest",
        "intent_rewrite",
        "scan_repo",
        "hybrid_retrieval",
    }

    feedback = store.add_feedback(
        result.run_id,
        helpful=False,
        failure_type="retrieval",
        comment="正确函数没有排在首位",
    )
    summary = store.feedback_summary()
    assert feedback.run_id == result.run_id
    assert summary["total"] == 1
    assert summary["helpful_rate"] == 0.0
    assert summary["failure_types"] == {"retrieval": 1}


def test_feedback_rejects_unknown_run() -> None:
    store = AuditStore(":memory:")

    try:
        store.add_feedback("missing", helpful=True)
    except ValueError as exc:
        assert "找不到" in str(exc)
    else:
        raise AssertionError("unknown run feedback must be rejected")
