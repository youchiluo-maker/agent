from pathlib import Path


def test_api_analysis_audit_and_feedback(monkeypatch, tmp_path: Path) -> None:
    pytest = __import__("pytest")
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    import api_app

    monkeypatch.setenv("REPOPILOT_AUDIT_DB", str(tmp_path / "audit.db"))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")
    monkeypatch.setenv("SILICONFLOW_API_KEY", "")
    api_app.get_store.cache_clear()
    client = TestClient(api_app.app)

    health = client.get("/healthz")
    assert health.status_code == 200
    assert health.json()["service"] == "repopilot"

    response = client.post(
        "/v1/analyze",
        json={
            "issue": "支付成功后库存没有扣减，请定位问题",
            "repo_path": str(Path(__file__).parents[1] / "sample_repo"),
            "mode": "local",
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["run_id"]
    assert payload["retrieval_strategy"] == "hybrid"

    detail = client.get(f"/v1/runs/{payload['run_id']}")
    assert detail.status_code == 200
    assert detail.json()["intent"]

    feedback = client.post(
        f"/v1/runs/{payload['run_id']}/feedback",
        json={"helpful": False, "failure_type": "diagnosis", "comment": "证据不足"},
    )
    assert feedback.status_code == 200
    summary = client.get("/v1/feedback/summary").json()
    assert summary["total"] == 1
    assert summary["failure_types"] == {"diagnosis": 1}


def test_api_token_guard(monkeypatch, tmp_path: Path) -> None:
    pytest = __import__("pytest")
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    import api_app

    monkeypatch.setenv("REPOPILOT_AUDIT_DB", str(tmp_path / "audit.db"))
    monkeypatch.setenv("REPOPILOT_API_TOKEN", "expected")
    api_app.get_store.cache_clear()
    client = TestClient(api_app.app)

    assert client.get("/v1/runs").status_code == 401
    assert client.get("/v1/runs", headers={"X-API-Key": "expected"}).status_code == 200
