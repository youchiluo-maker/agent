from __future__ import annotations

from functools import lru_cache
import os
from pathlib import Path
import secrets
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, status
from pydantic import BaseModel, Field

from swe_agent.config import load_settings
from swe_agent.llm_client import DeepSeekClient
from swe_agent.runtime import AuditStore
from swe_agent.service import RepoPilotService


class AnalyzeRequest(BaseModel):
    issue: str = Field(min_length=1, max_length=4000)
    repo_path: str = "sample_repo"
    mode: Literal["local", "model"] = "local"
    model: str | None = None


class FeedbackRequest(BaseModel):
    helpful: bool
    failure_type: Literal[
        "none", "retrieval", "test", "diagnosis", "patch", "latency", "other"
    ] = "none"
    comment: str = Field(default="", max_length=2000)


def require_api_key(x_api_key: Annotated[str | None, Header()] = None) -> None:
    expected = os.getenv("REPOPILOT_API_TOKEN")
    if expected and (not x_api_key or not secrets.compare_digest(x_api_key, expected)):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="缺少或错误的 API Key。",
        )


@lru_cache(maxsize=1)
def get_store() -> AuditStore:
    return AuditStore(os.getenv("REPOPILOT_AUDIT_DB", ".repopilot/audit.db"))


app = FastAPI(
    title="RepoPilot API",
    version="0.2.0",
    description="Evidence-driven diagnostics for Python repositories.",
)


@app.get("/healthz")
def healthz() -> dict[str, object]:
    return {
        "status": "ok",
        "service": "repopilot",
        "model_configured": load_settings().model_configured,
    }


@app.post("/v1/analyze", dependencies=[Depends(require_api_key)])
def analyze(request: AnalyzeRequest) -> dict:
    settings = load_settings()
    client = None
    model = request.model or settings.default_model
    if request.mode == "model":
        if not settings.model_configured:
            raise HTTPException(status_code=422, detail="模型模式需要配置 API Key。")
        client = DeepSeekClient(settings)
    try:
        result = RepoPilotService(get_store()).analyze(
            request.issue,
            Path(request.repo_path),
            client=client,
            model=model,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "run_id": result.run_id,
        "status": result.report.status if result.report else "evidence_insufficient",
        "intent": result.intent,
        "risk": result.risk,
        "retrieval_strategy": result.retrieval_strategy,
        "retrieval_channels": result.retrieval_channels,
        "candidate_files": [match["path"] for match in result.matches],
        "root_cause": result.summary,
        "report_source": result.report_source,
        "fallback_used": result.fallback_used,
        "trace": result.node_trace,
    }


@app.get("/v1/runs", dependencies=[Depends(require_api_key)])
def recent_runs(limit: int = 20) -> dict[str, object]:
    return {"items": [record.to_dict() for record in get_store().recent_runs(limit)]}


@app.get("/v1/runs/{run_id}", dependencies=[Depends(require_api_key)])
def get_run(run_id: str) -> dict:
    record = get_store().get_run(run_id)
    if record is None:
        raise HTTPException(status_code=404, detail="找不到对应的运行记录。")
    return record.to_dict()


@app.post("/v1/runs/{run_id}/feedback", dependencies=[Depends(require_api_key)])
def add_feedback(run_id: str, request: FeedbackRequest) -> dict:
    try:
        record = get_store().add_feedback(
            run_id,
            helpful=request.helpful,
            failure_type=request.failure_type,
            comment=request.comment,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"feedback_id": record.feedback_id, "run_id": record.run_id}


@app.get("/v1/feedback/summary", dependencies=[Depends(require_api_key)])
def feedback_summary() -> dict[str, object]:
    return get_store().feedback_summary()
