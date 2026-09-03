from __future__ import annotations

from pathlib import Path
import time

from .llm_client import DeepSeekClient, LLMClientError
from .orchestrator import AgentResult, DeepSeekAgent, MockAgent, build_local_diagnostic_report
from .runtime import AuditStore, RunRecord, RunTrace
from .tools import run_tests


class RepoPilotService:
    """Stable application boundary shared by Streamlit, benchmarks and future APIs."""

    def __init__(self, audit_store: AuditStore | None = None) -> None:
        self.audit_store = audit_store

    def analyze(
        self,
        issue: str,
        repo_root: Path,
        *,
        client: DeepSeekClient | None = None,
        model: str = "local",
        retrieval_strategy: str = "hybrid",
    ) -> AgentResult:
        if not issue.strip():
            raise ValueError("任务描述不能为空。")
        root = repo_root.expanduser().resolve()
        if not root.is_dir():
            raise ValueError(f"找不到代码仓库目录：{root}")
        started = time.perf_counter()
        mode = "model" if client is not None else "local"
        error = ""
        try:
            if client is not None:
                try:
                    result = DeepSeekAgent(client).run(issue, root, model)
                except LLMClientError as exc:
                    error = str(exc)
                    trace = RunTrace()
                    test_result = trace.execute("pytest", lambda: run_tests(root))
                    result = MockAgent().run(
                        issue,
                        root,
                        test_result=test_result,
                        retrieval_strategy=retrieval_strategy,
                        trace=trace,
                    )
                    result.report = build_local_diagnostic_report(
                        result, reason="模型调用失败，已保留本地证据。"
                    )
                    result.report_source = "local_fallback"
                    result.fallback_used = True
                    result.summary = result.report.root_cause
            else:
                trace = RunTrace()
                test_result = trace.execute("pytest", lambda: run_tests(root))
                result = MockAgent().run(
                    issue,
                    root,
                    test_result=test_result,
                    retrieval_strategy=retrieval_strategy,
                    trace=trace,
                )
            self._record(result, issue, root, mode, model, time.perf_counter() - started, error)
            return result
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            raise

    def _record(
        self,
        result: AgentResult,
        issue: str,
        repo_root: Path,
        mode: str,
        model: str,
        duration_seconds: float,
        error: str,
    ) -> None:
        if self.audit_store is None:
            return
        test_status = "not_run"
        if result.test_result is not None:
            test_status = (
                "timeout"
                if result.test_result.timed_out
                else "passed" if result.test_result.passed else "failed"
            )
        self.audit_store.append_run(
            RunRecord(
                run_id=result.run_id,
                created_at=RunTrace().started_at,
                issue=issue.strip(),
                repo_path=str(repo_root),
                mode=mode,
                model=model,
                status=result.report.status if result.report else "evidence_insufficient",
                intent=result.intent,
                risk=result.risk,
                retrieval_strategy=result.retrieval_strategy,
                candidate_count=len(result.chunks),
                test_status=test_status,
                report_source=result.report_source,
                duration_seconds=duration_seconds,
                fallback_used=result.fallback_used,
                root_cause=result.summary,
                error=error,
                trace=tuple(result.node_trace),
            )
        )
