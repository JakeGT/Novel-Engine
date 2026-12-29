"""Storage adapters for Simulated Beta Reader runs and scene notes (ADR-031, WRT-005)."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text

from backend.core.database import session_scope
from backend.domain.beta_reader import (
    BetaLens,
    BetaReaderNote,
    BetaReaderRun,
    BetaRunStatus,
)

_RUN_COLS = (
    "workspace_id, project_id, id, branch_id, job_id, lens, custom_lens, scope_kind, "
    "scope_id, status, model, scene_count, scenes_completed, mental_model, takeaway_report, "
    "created_by, created_at, updated_at, completed_at"
)

_NOTE_COLS = (
    "workspace_id, project_id, id, run_id, plan_id, scene_number, scene_title, source_id, "
    "version_id, summary_reaction, emotional_arc, questions_raised, predictions, "
    "confusion_points, highlights, engagement_score, mental_model_snapshot, created_at"
)


def _as_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw:
        try:
            loaded = json.loads(raw)
            return loaded if isinstance(loaded, dict) else {}
        except ValueError:
            return {}
    return {}


def _as_str_tuple(raw: Any) -> tuple[str, ...]:
    if isinstance(raw, (list, tuple)):
        return tuple(str(x) for x in raw)
    if isinstance(raw, str) and raw:
        try:
            loaded = json.loads(raw)
            if isinstance(loaded, list):
                return tuple(str(x) for x in loaded)
        except ValueError:
            return ()
    return ()


def _row_run(r: Any) -> BetaReaderRun:
    takeaway = _as_dict(r[14]) if r[14] is not None else None
    status_val: BetaRunStatus = r[9]
    return BetaReaderRun(
        workspace_id=r[0],
        project_id=r[1],
        id=r[2],
        branch_id=r[3],
        job_id=r[4],
        lens=BetaLens(r[5]),
        custom_lens=r[6] or "",
        scope_kind=r[7] or "whole",
        scope_id=r[8],
        status=status_val,
        model=r[10] or "",
        scene_count=int(r[11] or 0),
        scenes_completed=int(r[12] or 0),
        mental_model=_as_dict(r[13]),
        takeaway_report=takeaway,
        created_by=r[15],
        created_at=r[16],
        updated_at=r[17],
        completed_at=r[18],
    )


def _row_note(r: Any) -> BetaReaderNote:
    return BetaReaderNote(
        workspace_id=r[0],
        project_id=r[1],
        id=r[2],
        run_id=r[3],
        plan_id=r[4],
        scene_number=int(r[5]),
        scene_title=r[6] or "",
        source_id=r[7],
        version_id=r[8],
        summary_reaction=r[9],
        emotional_arc=r[10] or "",
        questions_raised=_as_str_tuple(r[11]),
        predictions=_as_str_tuple(r[12]),
        confusion_points=_as_str_tuple(r[13]),
        highlights=_as_str_tuple(r[14]),
        engagement_score=3 if r[15] is None else int(r[15]),
        mental_model_snapshot=_as_dict(r[16]),
        created_at=r[17],
    )


class PostgresBetaReaderStore:
    def __init__(self, session_factory: Any) -> None:
        self._factory = session_factory

    async def save_run(self, run: BetaReaderRun) -> None:
        async with session_scope(self._factory) as session:
            await session.execute(
                text(
                    """
                    INSERT INTO beta_reader_runs (
                        workspace_id, project_id, id, branch_id, job_id, lens, custom_lens,
                        scope_kind, scope_id, status, model, scene_count, scenes_completed,
                        mental_model, takeaway_report, created_by, created_at, updated_at, completed_at
                    ) VALUES (
                        :workspace_id, :project_id, :id, :branch_id, :job_id, :lens, :custom_lens,
                        :scope_kind, :scope_id, :status, :model, :scene_count, :scenes_completed,
                        CAST(:mental_model AS jsonb), CAST(:takeaway_report AS jsonb), :created_by,
                        :created_at, :updated_at, :completed_at
                    )
                    ON CONFLICT (workspace_id, project_id, id) DO UPDATE SET
                        job_id = EXCLUDED.job_id,
                        status = EXCLUDED.status,
                        model = EXCLUDED.model,
                        scene_count = EXCLUDED.scene_count,
                        scenes_completed = EXCLUDED.scenes_completed,
                        mental_model = EXCLUDED.mental_model,
                        takeaway_report = EXCLUDED.takeaway_report,
                        updated_at = EXCLUDED.updated_at,
                        completed_at = EXCLUDED.completed_at
                    """
                ),
                {
                    "workspace_id": run.workspace_id,
                    "project_id": run.project_id,
                    "id": run.id,
                    "branch_id": run.branch_id,
                    "job_id": run.job_id,
                    "lens": run.lens.value,
                    "custom_lens": run.custom_lens,
                    "scope_kind": run.scope_kind,
                    "scope_id": run.scope_id,
                    "status": run.status,
                    "model": run.model,
                    "scene_count": run.scene_count,
                    "scenes_completed": run.scenes_completed,
                    "mental_model": json.dumps(run.mental_model),
                    "takeaway_report": (
                        json.dumps(run.takeaway_report) if run.takeaway_report is not None else None
                    ),
                    "created_by": run.created_by,
                    "created_at": run.created_at,
                    "updated_at": run.updated_at,
                    "completed_at": run.completed_at,
                },
            )

    async def get_run(
        self, workspace_id: str, project_id: str, run_id: str
    ) -> BetaReaderRun | None:
        async with session_scope(self._factory) as session:
            row = (
                await session.execute(
                    text(
                        f"SELECT {_RUN_COLS} FROM beta_reader_runs "
                        "WHERE workspace_id = :w AND project_id = :p AND id = :id"
                    ),
                    {"w": workspace_id, "p": project_id, "id": run_id},
                )
            ).fetchone()
        return _row_run(row) if row else None

    async def list_runs(
        self,
        workspace_id: str,
        project_id: str,
        *,
        branch_id: str | None = None,
        limit: int = 30,
    ) -> list[BetaReaderRun]:
        clauses = ["workspace_id = :w", "project_id = :p"]
        params: dict[str, Any] = {"w": workspace_id, "p": project_id, "limit": limit}
        if branch_id is None:
            clauses.append("branch_id IS NULL")
        else:
            clauses.append("branch_id = :bid")
            params["bid"] = branch_id
        where = " AND ".join(clauses)
        async with session_scope(self._factory) as session:
            rows = (
                await session.execute(
                    text(
                        f"SELECT {_RUN_COLS} FROM beta_reader_runs WHERE {where} "
                        "ORDER BY created_at DESC LIMIT :limit"
                    ),
                    params,
                )
            ).fetchall()
        return [_row_run(r) for r in rows]

    async def save_note(self, note: BetaReaderNote) -> None:
        async with session_scope(self._factory) as session:
            await session.execute(
                text(
                    """
                    INSERT INTO beta_reader_notes (
                        workspace_id, project_id, id, run_id, plan_id, scene_number, scene_title,
                        source_id, version_id, summary_reaction, emotional_arc, questions_raised,
                        predictions, confusion_points, highlights, engagement_score,
                        mental_model_snapshot, created_at
                    ) VALUES (
                        :workspace_id, :project_id, :id, :run_id, :plan_id, :scene_number, :scene_title,
                        :source_id, :version_id, :summary_reaction, :emotional_arc,
                        CAST(:questions_raised AS jsonb), CAST(:predictions AS jsonb),
                        CAST(:confusion_points AS jsonb), CAST(:highlights AS jsonb),
                        :engagement_score, CAST(:mental_model_snapshot AS jsonb), :created_at
                    )
                    ON CONFLICT (workspace_id, project_id, id) DO UPDATE SET
                        summary_reaction = EXCLUDED.summary_reaction,
                        emotional_arc = EXCLUDED.emotional_arc,
                        questions_raised = EXCLUDED.questions_raised,
                        predictions = EXCLUDED.predictions,
                        confusion_points = EXCLUDED.confusion_points,
                        highlights = EXCLUDED.highlights,
                        engagement_score = EXCLUDED.engagement_score,
                        mental_model_snapshot = EXCLUDED.mental_model_snapshot
                    """
                ),
                {
                    "workspace_id": note.workspace_id,
                    "project_id": note.project_id,
                    "id": note.id,
                    "run_id": note.run_id,
                    "plan_id": note.plan_id,
                    "scene_number": note.scene_number,
                    "scene_title": note.scene_title,
                    "source_id": note.source_id,
                    "version_id": note.version_id,
                    "summary_reaction": note.summary_reaction,
                    "emotional_arc": note.emotional_arc,
                    "questions_raised": json.dumps(list(note.questions_raised)),
                    "predictions": json.dumps(list(note.predictions)),
                    "confusion_points": json.dumps(list(note.confusion_points)),
                    "highlights": json.dumps(list(note.highlights)),
                    "engagement_score": note.engagement_score,
                    "mental_model_snapshot": json.dumps(note.mental_model_snapshot),
                    "created_at": note.created_at,
                },
            )

    async def list_notes(
        self, workspace_id: str, project_id: str, run_id: str
    ) -> list[BetaReaderNote]:
        async with session_scope(self._factory) as session:
            rows = (
                await session.execute(
                    text(
                        f"SELECT {_NOTE_COLS} FROM beta_reader_notes "
                        "WHERE workspace_id = :w AND project_id = :p AND run_id = :rid "
                        "ORDER BY scene_number ASC, created_at ASC"
                    ),
                    {"w": workspace_id, "p": project_id, "rid": run_id},
                )
            ).fetchall()
        return [_row_note(r) for r in rows]


class InMemoryBetaReaderStore:
    def __init__(self) -> None:
        self._runs: dict[tuple[str, str, str], BetaReaderRun] = {}
        self._notes: dict[tuple[str, str, str], list[BetaReaderNote]] = {}

    async def save_run(self, run: BetaReaderRun) -> None:
        self._runs[(run.workspace_id, run.project_id, run.id)] = run

    async def get_run(
        self, workspace_id: str, project_id: str, run_id: str
    ) -> BetaReaderRun | None:
        return self._runs.get((workspace_id, project_id, run_id))

    async def list_runs(
        self,
        workspace_id: str,
        project_id: str,
        *,
        branch_id: str | None = None,
        limit: int = 30,
    ) -> list[BetaReaderRun]:
        items = [
            r
            for (ws, prj, _), r in self._runs.items()
            if ws == workspace_id and prj == project_id and r.branch_id == branch_id
        ]
        items.sort(key=lambda r: r.created_at, reverse=True)
        return items[:limit]

    async def save_note(self, note: BetaReaderNote) -> None:
        key = (note.workspace_id, note.project_id, note.run_id)
        bucket = self._notes.setdefault(key, [])
        for idx, existing in enumerate(bucket):
            if existing.id == note.id:
                bucket[idx] = note
                return
        bucket.append(note)
        bucket.sort(key=lambda n: (n.scene_number, n.created_at))

    async def list_notes(
        self, workspace_id: str, project_id: str, run_id: str
    ) -> list[BetaReaderNote]:
        return list(self._notes.get((workspace_id, project_id, run_id), ()))


__all__ = ["InMemoryBetaReaderStore", "PostgresBetaReaderStore"]
