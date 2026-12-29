"""PostgreSQL and in-memory persistence for World Research Dossiers and Parallel Mappings (ADR-032)."""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.core.database import affected_rows, session_scope
from backend.domain.world_research import (
    DossierStatus,
    ParallelismMode,
    ResearchEffort,
    WorldDossierContent,
    WorldParallelMapping,
    WorldResearchDossier,
)

logger = logging.getLogger(__name__)

_DOSSIER_COLS = (
    "workspace_id, project_id, id, branch_id, anchor_query, era_genre_brief, "
    "parallelism_mode, effort, status, drill_down_entity_id, job_id, proposal_id, "
    "content, created_by, created_at, updated_at"
)
_MAPPING_COLS = (
    "workspace_id, project_id, id, branch_id, dossier_id, canon_entity_id, "
    "fictional_name, real_world_name, real_world_kind, osm_id, wikidata_id, "
    "lat, lon, norm_x, norm_y, adaptation_notes, created_at, updated_at"
)


def _decode_content(raw: Any, *, dossier_id: str = "") -> WorldDossierContent:
    if isinstance(raw, WorldDossierContent):
        return raw.model_copy(deep=True)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            logger.warning("world_research.corrupt_json", extra={"dossier_id": dossier_id})
            return WorldDossierContent(notices=["Stored dossier payload could not be parsed."])
    if isinstance(raw, dict):
        try:
            return WorldDossierContent.model_validate(raw)
        except PydanticValidationError:
            logger.warning(
                "world_research.invalid_content",
                exc_info=True,
                extra={"dossier_id": dossier_id},
            )
            return WorldDossierContent(notices=["Stored dossier payload failed validation."])
    return WorldDossierContent()


class PostgresWorldResearchStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = session_factory

    async def save_dossier(self, dossier: WorldResearchDossier) -> None:
        async with session_scope(self._factory) as session:
            await session.execute(
                text(
                    """
                    INSERT INTO world_research_dossiers (
                        workspace_id, project_id, id, branch_id, anchor_query, era_genre_brief,
                        parallelism_mode, effort, status, drill_down_entity_id, job_id,
                        proposal_id, content, created_by, created_at, updated_at
                    ) VALUES (
                        :w, :p, :id, :b, :anchor, :brief,
                        :mode, :effort, :status, :drill, :job,
                        :prop, CAST(:content AS jsonb), :cb, :ca, :ua
                    )
                    ON CONFLICT (workspace_id, project_id, id) DO UPDATE SET
                        anchor_query = EXCLUDED.anchor_query,
                        era_genre_brief = EXCLUDED.era_genre_brief,
                        parallelism_mode = EXCLUDED.parallelism_mode,
                        effort = EXCLUDED.effort,
                        status = EXCLUDED.status,
                        drill_down_entity_id = EXCLUDED.drill_down_entity_id,
                        job_id = EXCLUDED.job_id,
                        proposal_id = EXCLUDED.proposal_id,
                        content = EXCLUDED.content,
                        updated_at = EXCLUDED.updated_at
                    """
                ),
                {
                    "w": dossier.workspace_id,
                    "p": dossier.project_id,
                    "id": dossier.id,
                    "b": dossier.branch_id,
                    "anchor": dossier.anchor_query,
                    "brief": dossier.era_genre_brief,
                    "mode": dossier.parallelism_mode.value,
                    "effort": dossier.effort.value,
                    "status": dossier.status.value,
                    "drill": dossier.drill_down_entity_id,
                    "job": dossier.job_id,
                    "prop": dossier.proposal_id,
                    "content": json.dumps(dossier.content.model_dump(mode="json")),
                    "cb": dossier.created_by,
                    "ca": dossier.created_at,
                    "ua": dossier.updated_at,
                },
            )

    def _row_to_dossier(self, r: Any) -> WorldResearchDossier:
        did = str(r[2])
        return WorldResearchDossier(
            workspace_id=str(r[0]),
            project_id=str(r[1]),
            id=did,
            branch_id=str(r[3]) if r[3] is not None else None,
            anchor_query=str(r[4]),
            era_genre_brief=str(r[5] or ""),
            parallelism_mode=ParallelismMode(str(r[6])),
            effort=ResearchEffort(str(r[7])),
            status=DossierStatus(str(r[8])),
            drill_down_entity_id=str(r[9]) if r[9] is not None else None,
            job_id=str(r[10]) if r[10] is not None else None,
            proposal_id=str(r[11]) if r[11] is not None else None,
            content=_decode_content(r[12], dossier_id=did),
            created_by=str(r[13]) if r[13] is not None else None,
            created_at=r[14],
            updated_at=r[15],
        )

    async def get_dossier(
        self, workspace_id: str, project_id: str, dossier_id: str
    ) -> WorldResearchDossier | None:
        async with session_scope(self._factory) as session:
            r = (
                await session.execute(
                    text(
                        f"SELECT {_DOSSIER_COLS} FROM world_research_dossiers "
                        "WHERE workspace_id = :w AND project_id = :p AND id = :id"
                    ),
                    {"w": workspace_id, "p": project_id, "id": dossier_id},
                )
            ).fetchone()
        return self._row_to_dossier(r) if r else None

    async def list_dossiers(
        self,
        workspace_id: str,
        project_id: str,
        *,
        branch_id: str | None = None,
        all_branches: bool = False,
        limit: int = 50,
    ) -> list[WorldResearchDossier]:
        async with session_scope(self._factory) as session:
            if all_branches:
                rows = (
                    await session.execute(
                        text(
                            f"SELECT {_DOSSIER_COLS} FROM world_research_dossiers "
                            "WHERE workspace_id = :w AND project_id = :p "
                            "ORDER BY updated_at DESC, id DESC LIMIT :limit"
                        ),
                        {"w": workspace_id, "p": project_id, "limit": limit},
                    )
                ).fetchall()
            elif branch_id is None:
                rows = (
                    await session.execute(
                        text(
                            f"SELECT {_DOSSIER_COLS} FROM world_research_dossiers "
                            "WHERE workspace_id = :w AND project_id = :p AND branch_id IS NULL "
                            "ORDER BY updated_at DESC, id DESC LIMIT :limit"
                        ),
                        {"w": workspace_id, "p": project_id, "limit": limit},
                    )
                ).fetchall()
            else:
                rows = (
                    await session.execute(
                        text(
                            f"SELECT {_DOSSIER_COLS} FROM world_research_dossiers "
                            "WHERE workspace_id = :w AND project_id = :p AND branch_id = :b "
                            "ORDER BY updated_at DESC, id DESC LIMIT :limit"
                        ),
                        {"w": workspace_id, "p": project_id, "b": branch_id, "limit": limit},
                    )
                ).fetchall()
        return [self._row_to_dossier(r) for r in rows]

    async def delete_dossier(self, workspace_id: str, project_id: str, dossier_id: str) -> bool:
        async with session_scope(self._factory) as session:
            await session.execute(
                text(
                    "DELETE FROM world_parallel_mappings "
                    "WHERE workspace_id = :w AND project_id = :p AND dossier_id = :id"
                ),
                {"w": workspace_id, "p": project_id, "id": dossier_id},
            )
            res: Any = await session.execute(
                text(
                    "DELETE FROM world_research_dossiers "
                    "WHERE workspace_id = :w AND project_id = :p AND id = :id"
                ),
                {"w": workspace_id, "p": project_id, "id": dossier_id},
            )
        return bool(affected_rows(res))

    @staticmethod
    def _mapping_params(mapping: WorldParallelMapping) -> dict[str, Any]:
        return {
            "w": mapping.workspace_id,
            "p": mapping.project_id,
            "id": mapping.id,
            "b": mapping.branch_id,
            "did": mapping.dossier_id,
            "eid": mapping.canon_entity_id,
            "fname": mapping.fictional_name,
            "rname": mapping.real_world_name,
            "rkind": mapping.real_world_kind,
            "osm": mapping.osm_id,
            "wd": mapping.wikidata_id,
            "lat": mapping.lat,
            "lon": mapping.lon,
            "nx": mapping.norm_x,
            "ny": mapping.norm_y,
            "notes": mapping.adaptation_notes,
            "ca": mapping.created_at,
            "ua": mapping.updated_at,
        }

    _UPSERT_MAPPING_SQL = text(
        """
        INSERT INTO world_parallel_mappings (
            workspace_id, project_id, id, branch_id, dossier_id, canon_entity_id,
            fictional_name, real_world_name, real_world_kind, osm_id, wikidata_id,
            lat, lon, norm_x, norm_y, adaptation_notes, created_at, updated_at
        ) VALUES (
            :w, :p, :id, :b, :did, :eid,
            :fname, :rname, :rkind, :osm, :wd,
            :lat, :lon, :nx, :ny, :notes, :ca, :ua
        )
        ON CONFLICT (workspace_id, project_id, id) DO UPDATE SET
            fictional_name = EXCLUDED.fictional_name,
            real_world_name = EXCLUDED.real_world_name,
            real_world_kind = EXCLUDED.real_world_kind,
            osm_id = EXCLUDED.osm_id,
            wikidata_id = EXCLUDED.wikidata_id,
            lat = EXCLUDED.lat,
            lon = EXCLUDED.lon,
            norm_x = EXCLUDED.norm_x,
            norm_y = EXCLUDED.norm_y,
            adaptation_notes = EXCLUDED.adaptation_notes,
            updated_at = EXCLUDED.updated_at
        """
    )

    async def save_mapping(self, mapping: WorldParallelMapping) -> None:
        async with session_scope(self._factory) as session:
            await session.execute(self._UPSERT_MAPPING_SQL, self._mapping_params(mapping))

    async def save_mappings(self, mappings: Sequence[WorldParallelMapping]) -> None:
        if not mappings:
            return
        async with session_scope(self._factory) as session:
            for mapping in mappings:
                await session.execute(self._UPSERT_MAPPING_SQL, self._mapping_params(mapping))

    def _row_to_mapping(self, r: Any) -> WorldParallelMapping:
        return WorldParallelMapping(
            workspace_id=str(r[0]),
            project_id=str(r[1]),
            id=str(r[2]),
            branch_id=str(r[3]) if r[3] is not None else None,
            dossier_id=str(r[4]),
            canon_entity_id=str(r[5]),
            fictional_name=str(r[6]),
            real_world_name=str(r[7]),
            real_world_kind=str(r[8] or "district"),
            osm_id=str(r[9]) if r[9] is not None else None,
            wikidata_id=str(r[10]) if r[10] is not None else None,
            lat=float(r[11]) if r[11] is not None else None,
            lon=float(r[12]) if r[12] is not None else None,
            norm_x=float(r[13]) if r[13] is not None else None,
            norm_y=float(r[14]) if r[14] is not None else None,
            adaptation_notes=str(r[15] or ""),
            created_at=r[16],
            updated_at=r[17],
        )

    async def list_mappings(
        self,
        workspace_id: str,
        project_id: str,
        *,
        branch_id: str | None = None,
        all_branches: bool = False,
        dossier_id: str | None = None,
    ) -> list[WorldParallelMapping]:
        clauses = ["workspace_id = :w", "project_id = :p"]
        params: dict[str, Any] = {"w": workspace_id, "p": project_id}
        if not all_branches:
            if branch_id is None:
                clauses.append("branch_id IS NULL")
            else:
                clauses.append("branch_id = :b")
                params["b"] = branch_id
        if dossier_id is not None:
            clauses.append("dossier_id = :did")
            params["did"] = dossier_id
        sql = (
            f"SELECT {_MAPPING_COLS} FROM world_parallel_mappings "
            f"WHERE {' AND '.join(clauses)} ORDER BY created_at ASC, id ASC"
        )
        async with session_scope(self._factory) as session:
            rows = (await session.execute(text(sql), params)).fetchall()
        return [self._row_to_mapping(r) for r in rows]

    async def get_mapping_by_entity(
        self,
        workspace_id: str,
        project_id: str,
        canon_entity_id: str,
        *,
        branch_id: str | None = None,
    ) -> WorldParallelMapping | None:
        """Indexed entity lookup on active branch with main-branch fallback for inherited entities."""
        async with session_scope(self._factory) as session:
            row = (
                await session.execute(
                    text(
                        f"SELECT {_MAPPING_COLS} FROM world_parallel_mappings "
                        "WHERE workspace_id = :w AND project_id = :p "
                        "AND canon_entity_id = :eid AND branch_id IS NOT DISTINCT FROM :b "
                        "ORDER BY created_at DESC, id DESC LIMIT 1"
                    ),
                    {"w": workspace_id, "p": project_id, "eid": canon_entity_id, "b": branch_id},
                )
            ).fetchone()
            if row is None and branch_id is not None:
                row = (
                    await session.execute(
                        text(
                            f"SELECT {_MAPPING_COLS} FROM world_parallel_mappings "
                            "WHERE workspace_id = :w AND project_id = :p "
                            "AND canon_entity_id = :eid AND branch_id IS NULL "
                            "ORDER BY created_at DESC, id DESC LIMIT 1"
                        ),
                        {"w": workspace_id, "p": project_id, "eid": canon_entity_id},
                    )
                ).fetchone()
        return self._row_to_mapping(row) if row is not None else None


class InMemoryWorldResearchStore:
    def __init__(self) -> None:
        self._dossiers: dict[tuple[str, str, str], WorldResearchDossier] = {}
        self._mappings: dict[tuple[str, str, str], WorldParallelMapping] = {}

    @staticmethod
    def _clone_dossier(d: WorldResearchDossier) -> WorldResearchDossier:
        return replace(d, content=d.content.model_copy(deep=True))

    async def save_dossier(self, dossier: WorldResearchDossier) -> None:
        key = (dossier.workspace_id, dossier.project_id, dossier.id)
        existing = self._dossiers.get(key)
        cloned = self._clone_dossier(dossier)
        if existing is not None:
            cloned = replace(cloned, branch_id=existing.branch_id, created_at=existing.created_at)
        self._dossiers[key] = cloned

    async def get_dossier(
        self, workspace_id: str, project_id: str, dossier_id: str
    ) -> WorldResearchDossier | None:
        found = self._dossiers.get((workspace_id, project_id, dossier_id))
        return self._clone_dossier(found) if found is not None else None

    async def list_dossiers(
        self,
        workspace_id: str,
        project_id: str,
        *,
        branch_id: str | None = None,
        all_branches: bool = False,
        limit: int = 50,
    ) -> list[WorldResearchDossier]:
        items = [
            self._clone_dossier(d)
            for (w, p, _), d in self._dossiers.items()
            if w == workspace_id and p == project_id and (all_branches or d.branch_id == branch_id)
        ]
        items.sort(key=lambda d: (d.updated_at, d.id), reverse=True)
        return items[:limit]

    async def delete_dossier(self, workspace_id: str, project_id: str, dossier_id: str) -> bool:
        for k in [
            key
            for key, m in self._mappings.items()
            if key[0] == workspace_id and key[1] == project_id and m.dossier_id == dossier_id
        ]:
            del self._mappings[k]
        return self._dossiers.pop((workspace_id, project_id, dossier_id), None) is not None

    async def save_mapping(self, mapping: WorldParallelMapping) -> None:
        key = (mapping.workspace_id, mapping.project_id, mapping.id)
        existing = self._mappings.get(key)
        if existing is not None:
            self._mappings[key] = replace(
                mapping,
                branch_id=existing.branch_id,
                dossier_id=existing.dossier_id,
                canon_entity_id=existing.canon_entity_id,
                created_at=existing.created_at,
            )
        else:
            self._mappings[key] = mapping

    async def save_mappings(self, mappings: Sequence[WorldParallelMapping]) -> None:
        for mapping in mappings:
            await self.save_mapping(mapping)

    async def list_mappings(
        self,
        workspace_id: str,
        project_id: str,
        *,
        branch_id: str | None = None,
        all_branches: bool = False,
        dossier_id: str | None = None,
    ) -> list[WorldParallelMapping]:
        items = [
            m
            for (w, p, _), m in self._mappings.items()
            if w == workspace_id
            and p == project_id
            and (all_branches or m.branch_id == branch_id)
            and (dossier_id is None or m.dossier_id == dossier_id)
        ]
        items.sort(key=lambda m: (m.created_at, m.id))
        return items

    async def get_mapping_by_entity(
        self,
        workspace_id: str,
        project_id: str,
        canon_entity_id: str,
        *,
        branch_id: str | None = None,
    ) -> WorldParallelMapping | None:
        items = await self.list_mappings(workspace_id, project_id, branch_id=branch_id)
        for m in reversed(items):
            if m.canon_entity_id == canon_entity_id:
                return m
        if branch_id is not None:
            main_items = await self.list_mappings(workspace_id, project_id, branch_id=None)
            for m in reversed(main_items):
                if m.canon_entity_id == canon_entity_id:
                    return m
        return None


__all__ = [
    "InMemoryWorldResearchStore",
    "PostgresWorldResearchStore",
]
