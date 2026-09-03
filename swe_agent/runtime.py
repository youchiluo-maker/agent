from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import threading
import time
from typing import Callable, TypeVar
from uuid import uuid4


T = TypeVar("T")


@dataclass(frozen=True)
class NodeTrace:
    node: str
    status: str
    duration_seconds: float
    detail: str = ""


@dataclass
class RunTrace:
    run_id: str = field(default_factory=lambda: uuid4().hex[:12])
    started_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    )
    nodes: list[NodeTrace] = field(default_factory=list)

    def execute(self, node: str, operation: Callable[[], T], detail: str = "") -> T:
        started = time.perf_counter()
        try:
            value = operation()
        except Exception as exc:
            self.nodes.append(
                NodeTrace(node, "failed", time.perf_counter() - started, f"{type(exc).__name__}: {exc}")
            )
            raise
        self.nodes.append(NodeTrace(node, "success", time.perf_counter() - started, detail))
        return value


@dataclass(frozen=True)
class RunRecord:
    run_id: str
    created_at: str
    issue: str
    repo_path: str
    mode: str
    model: str
    status: str
    intent: str
    risk: str
    retrieval_strategy: str
    candidate_count: int
    test_status: str
    report_source: str
    duration_seconds: float
    fallback_used: bool
    root_cause: str = ""
    error: str = ""
    trace: tuple[dict, ...] = ()

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class FeedbackRecord:
    feedback_id: str
    run_id: str
    created_at: str
    helpful: bool
    failure_type: str
    comment: str


class AuditStore:
    """Thread-safe local audit store shared by the UI and future HTTP entry points."""

    def __init__(self, path: str | Path = ".repopilot/audit.db") -> None:
        self.path = str(path)
        self._lock = threading.RLock()
        if self.path != ":memory:":
            Path(self.path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(self.path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._initialize()

    def _initialize(self) -> None:
        with self._lock:
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    issue TEXT NOT NULL,
                    repo_path TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    model TEXT NOT NULL,
                    status TEXT NOT NULL,
                    intent TEXT NOT NULL,
                    risk TEXT NOT NULL,
                    retrieval_strategy TEXT NOT NULL,
                    candidate_count INTEGER NOT NULL,
                    test_status TEXT NOT NULL,
                    report_source TEXT NOT NULL,
                    duration_seconds REAL NOT NULL,
                    fallback_used INTEGER NOT NULL,
                    root_cause TEXT NOT NULL,
                    error TEXT NOT NULL,
                    trace_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS feedback (
                    feedback_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    helpful INTEGER NOT NULL,
                    failure_type TEXT NOT NULL,
                    comment TEXT NOT NULL,
                    FOREIGN KEY(run_id) REFERENCES runs(run_id)
                );
                CREATE INDEX IF NOT EXISTS idx_runs_created_at ON runs(created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_feedback_run_id ON feedback(run_id);
                """
            )
            self._connection.commit()

    def append_run(self, record: RunRecord) -> None:
        payload = asdict(record)
        trace = payload.pop("trace")
        payload["fallback_used"] = int(record.fallback_used)
        payload["trace_json"] = json.dumps(trace, ensure_ascii=False)
        fields = list(payload)
        placeholders = ", ".join("?" for _ in fields)
        with self._lock:
            self._connection.execute(
                f"INSERT OR REPLACE INTO runs ({', '.join(fields)}) VALUES ({placeholders})",
                tuple(payload[field] for field in fields),
            )
            self._connection.commit()

    def recent_runs(self, limit: int = 20) -> list[RunRecord]:
        limit = min(100, max(1, int(limit)))
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._row_to_run(row) for row in rows]

    def get_run(self, run_id: str) -> RunRecord | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        return self._row_to_run(row) if row is not None else None

    def add_feedback(
        self,
        run_id: str,
        *,
        helpful: bool,
        failure_type: str = "none",
        comment: str = "",
    ) -> FeedbackRecord:
        if self.get_run(run_id) is None:
            raise ValueError("找不到对应的运行记录。")
        allowed = {"none", "retrieval", "test", "diagnosis", "patch", "latency", "other"}
        if failure_type not in allowed:
            raise ValueError("反馈类型不受支持。")
        record = FeedbackRecord(
            feedback_id=uuid4().hex[:12],
            run_id=run_id,
            created_at=datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            helpful=helpful,
            failure_type=failure_type,
            comment=comment.strip()[:2000],
        )
        with self._lock:
            self._connection.execute(
                "INSERT INTO feedback VALUES (?, ?, ?, ?, ?, ?)",
                (
                    record.feedback_id,
                    record.run_id,
                    record.created_at,
                    int(record.helpful),
                    record.failure_type,
                    record.comment,
                ),
            )
            self._connection.commit()
        return record

    def feedback_summary(self) -> dict[str, object]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT helpful, failure_type, COUNT(*) AS count FROM feedback GROUP BY helpful, failure_type"
            ).fetchall()
        total = sum(int(row["count"]) for row in rows)
        helpful = sum(int(row["count"]) for row in rows if row["helpful"])
        by_failure: dict[str, int] = {}
        for row in rows:
            failure_type = str(row["failure_type"])
            if failure_type != "none":
                by_failure[failure_type] = by_failure.get(failure_type, 0) + int(row["count"])
        return {
            "total": total,
            "helpful_rate": helpful / total if total else None,
            "failure_types": by_failure,
        }

    @staticmethod
    def _row_to_run(row: sqlite3.Row) -> RunRecord:
        return RunRecord(
            run_id=row["run_id"],
            created_at=row["created_at"],
            issue=row["issue"],
            repo_path=row["repo_path"],
            mode=row["mode"],
            model=row["model"],
            status=row["status"],
            intent=row["intent"],
            risk=row["risk"],
            retrieval_strategy=row["retrieval_strategy"],
            candidate_count=row["candidate_count"],
            test_status=row["test_status"],
            report_source=row["report_source"],
            duration_seconds=row["duration_seconds"],
            fallback_used=bool(row["fallback_used"]),
            root_cause=row["root_cause"],
            error=row["error"],
            trace=tuple(json.loads(row["trace_json"])),
        )
