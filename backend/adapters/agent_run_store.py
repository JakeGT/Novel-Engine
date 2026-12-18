"""Storage adapters for bounded agent harness runs and redacted step events (ADR-027)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import text

from backend.core.database import session_scope
from backend.domain.agent_harness import (
    AgentRunEvent,
    AgentRunMode,
    AgentRunRecord,
    AgentRunStatus,
)


def _row_to_run(r: Any) -> AgentRunRecord:
    return AgentRunRecord(
        workspace_id=r[0],
        project_id=r[1],
        id=r[2],
        mode=AgentRunMode(r[3]),
        status=AgentRunStatus(r[4]),
        branch_id=r[5],
        target_kind=r[6],
        target_id=r[7],
        job_id=r[8],
        actor_user_id=r[9],
        rounds_used=int(r[10]),
        tool_calls_used=int(r[11]),
        prompt_tokens=int(r[12]),
        completion_tokens=int(r[13]),
        web_touched=bool(r[14]),
        summary=r[15] or "",
        error_code=r[16],
        created_at=r[17],
        finished_at=r[18],
    )


def _row_to_event(r: Any) -> AgentRunEvent:
    return AgentRunEvent(
        workspace_id=r[0],
        project_id=r[1],
        run_id=r[2],
        seq=int(r[3]),
        kind=r[4],
        name=r[5],
        outcome=r[6],
        label=r[7],
        duration_ms=float(r[8]),
        tokens_delta=int(r[9]),
        created_at=r[10],
    )


_RUN_COLS = (
    "workspace_id, project_id, id, mode, status, branch_id, target_kind, target_id, "
    "job_id, actor_user_id, rounds_used, tool_calls_used, prompt_tokens, "
    "completion_tokens, web_touched, summary, error_code, created_at, finished_at"
)
_EVT_COLS = (
    "workspace_id, project_id, run_id, seq, kind, name, outcome, label, "
    "duration_ms, tokens_delta, created_at"
)


class PostgresAgentRunStore:
    def __init__(self, session_factory: object) -> None:
        self._factory = session_factory

    async def save_run(self, run: AgentRunRecord) -> None:
        async with session_scope(self._factory) as session:  # type: ignore[arg-type]
            await session.execute(
                text(
                    """
                    INSERT INTO agent_runs (
                        workspace_id, project_id, id, mode, status, branch_id,
                        target_kind, target_id, job_id, actor_user_id,
                        rounds_used, tool_calls_used, prompt_tokens, completion_tokens,
                        web_touched, summary, error_code, created_at, finished_at
                    ) VALUES (
                        :workspace_id, :project_id, :id, :mode, :status, :branch_id,
                        :target_kind, :target_id, :job_id, :actor_user_id,
                        :rounds_used, :tool_calls_used, :prompt_tokens, :completion_tokens,
                        :web_touched, :summary, :error_code, :created_at, :finished_at
                    )
                    ON CONFLICT (workspace_id, project_id, id) DO UPDATE SET
                        status = EXCLUDED.status,
                        rounds_used = EXCLUDED.rounds_used,
                        tool_calls_used = EXCLUDED.tool_calls_used,
                        prompt_tokens = EXCLUDED.prompt_tokens,
                        completion_tokens = EXCLUDED.completion_tokens,
                        web_touched = EXCLUDED.web_touched,
                        summary = EXCLUDED.summary,
                        error_code = EXCLUDED.error_code,
                        finished_at = EXCLUDED.finished_at
                    """
                ),
                {
                    "workspace_id": run.workspace_id,
                    "project_id": run.project_id,
                    "id": run.id,
                    "mode": run.mode.value,
                    "status": run.status.value,
                    "branch_id": run.branch_id,
                    "target_kind": run.target_kind,
                    "target_id": run.target_id,
                    "job_id": run.job_id,
                    "actor_user_id": run.actor_user_id,
                    "rounds_used": run.rounds_used,
                    "tool_calls_used": run.tool_calls_used,
                    "prompt_tokens": run.prompt_tokens,
                    "completion_tokens": run.completion_tokens,
                    "web_touched": run.web_touched,
                    "summary": run.summary,
                    "error_code": run.error_code,
                    "created_at": run.created_at,
                    "finished_at": run.finished_at,
                },
            )

    async def append_event(self, event: AgentRunEvent) -> None:
        async with session_scope(self._factory) as session:  # type: ignore[arg-type]
            await session.execute(
                text(
                    """
                    INSERT INTO agent_run_events (
                        workspace_id, project_id, run_id, seq, kind, name,
                        outcome, label, duration_ms, tokens_delta, created_at
                    ) VALUES (
                        :workspace_id, :project_id, :run_id, :seq, :kind, :name,
                        :outcome, :label, :duration_ms, :tokens_delta, :created_at
                    )
                    ON CONFLICT (workspace_id, project_id, run_id, seq) DO NOTHING
                    """
                ),
                {
                    "workspace_id": event.workspace_id,
                    "project_id": event.project_id,
                    "run_id": event.run_id,
                    "seq": event.seq,
                    "kind": event.kind,
                    "name": event.name,
                    "outcome": event.outcome,
                    "label": event.label,
                    "duration_ms": event.duration_ms,
                    "tokens_delta": event.tokens_delta,
                    "created_at": event.created_at,
                },
            )

    async def get_run(
        self, workspace_id: str, project_id: str, run_id: str
    ) -> AgentRunRecord | None:
        async with session_scope(self._factory) as session:  # type: ignore[arg-type]
            row = (
                await session.execute(
                    text(
                        f"SELECT {_RUN_COLS} FROM agent_runs "
                        "WHERE workspace_id = :w AND project_id = :p AND id = :id"
                    ),
                    {"w": workspace_id, "p": project_id, "id": run_id},
                )
            ).fetchone()
        return _row_to_run(row) if row else None

    async def list_events(
        self, workspace_id: str, project_id: str, run_id: str
    ) -> list[AgentRunEvent]:
        async with session_scope(self._factory) as session:  # type: ignore[arg-type]
            rows = (
                await session.execute(
                    text(
                        f"SELECT {_EVT_COLS} FROM agent_run_events "
                        "WHERE workspace_id = :w AND project_id = :p AND run_id = :id "
                        "ORDER BY seq ASC"
                    ),
                    {"w": workspace_id, "p": project_id, "id": run_id},
                )
            ).fetchall()
        return [_row_to_event(r) for r in rows]

    async def list_runs(
        self,
        workspace_id: str,
        project_id: str,
        *,
        job_id: str | None = None,
        limit: int = 30,
    ) -> list[AgentRunRecord]:
        clause = "workspace_id = :w AND project_id = :p"
        params: dict[str, object] = {"w": workspace_id, "p": project_id, "limit": limit}
        if job_id is not None:
            clause += " AND job_id = :job_id"
            params["job_id"] = job_id
        async with session_scope(self._factory) as session:  # type: ignore[arg-type]
            rows = (
                await session.execute(
                    text(
                        f"SELECT {_RUN_COLS} FROM agent_runs "
                        f"WHERE {clause} ORDER BY created_at DESC LIMIT :limit"
                    ),
                    params,
                )
            ).fetchall()
        return [_row_to_run(r) for r in rows]


class InMemoryAgentRunStore:
    """In-memory store matching ``PostgresAgentRunStore`` for hermetic tests."""

    def __init__(self) -> None:
        self._runs: dict[tuple[str, str, str], AgentRunRecord] = {}
        self._events: dict[tuple[str, str, str], list[AgentRunEvent]] = {}

    async def save_run(self, run: AgentRunRecord) -> None:
        self._runs[(run.workspace_id, run.project_id, run.id)] = run

    async def append_event(self, event: AgentRunEvent) -> None:
        key = (event.workspace_id, event.project_id, event.run_id)
        bucket = self._events.setdefault(key, [])
        if any(e.seq == event.seq for e in bucket):
            return
        bucket.append(event)
        bucket.sort(key=lambda e: e.seq)

    async def get_run(
        self, workspace_id: str, project_id: str, run_id: str
    ) -> AgentRunRecord | None:
        return self._runs.get((workspace_id, project_id, run_id))

    async def list_events(
        self, workspace_id: str, project_id: str, run_id: str
    ) -> list[AgentRunEvent]:
        return list(self._events.get((workspace_id, project_id, run_id), ()))

    async def list_runs(
        self,
        workspace_id: str,
        project_id: str,
        *,
        job_id: str | None = None,
        limit: int = 30,
    ) -> list[AgentRunRecord]:
        items = [
            r
            for (ws, prj, _), r in self._runs.items()
            if ws == workspace_id and prj == project_id and (job_id is None or r.job_id == job_id)
        ]
        items.sort(key=lambda r: r.created_at, reverse=True)
        return items[:limit]
