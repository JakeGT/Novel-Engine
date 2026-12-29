"""PostgreSQL and in-memory stores for character voice profiles, speech samples, and scene beat sheets (ADR-031)."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

from sqlalchemy import text

from backend.core.database import session_scope
from backend.domain.character_voice import (
    CharacterVoiceProfile,
    CharacterVoiceSample,
    SampleOrigin,
    SampleStatus,
    SceneBeat,
    SceneBeatSheet,
    SpeechRules,
)


def _json_load(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return default
    return value


def _norm_branch(branch_id: str | None) -> str | None:
    return branch_id if branch_id else None


def _row_profile(row: Any) -> CharacterVoiceProfile:
    return CharacterVoiceProfile(
        workspace_id=row[0],
        project_id=row[1],
        id=row[2],
        entity_id=row[3],
        branch_id=row[4],
        applies_from=float(row[5]) if row[5] is not None else None,
        applies_until=float(row[6]) if row[6] is not None else None,
        speech_rules=SpeechRules.from_dict(_json_load(row[7], {})),
        updated_by=row[8],
        created_at=row[9],
        updated_at=row[10],
    )


def _row_sample(row: Any) -> CharacterVoiceSample:
    return CharacterVoiceSample(
        workspace_id=row[0],
        project_id=row[1],
        id=row[2],
        entity_id=row[3],
        branch_id=row[4],
        line=row[5],
        register_tag=row[6] or "",
        partner_entity_id=row[7],
        note=row[8] or "",
        origin=SampleOrigin(row[9]),
        status=SampleStatus(row[10]),
        pinned=bool(row[11]),
        source_text_id=row[12],
        version_id=row[13],
        created_by=row[14],
        created_at=row[15],
    )


def _row_beat_sheet(row: Any) -> SceneBeatSheet:
    raw_beats = _json_load(row[6], [])
    beats = tuple(
        SceneBeat.from_dict(item, fallback_id=f"beat_{idx}")
        for idx, item in enumerate(raw_beats if isinstance(raw_beats, list) else [], start=1)
        if isinstance(item, dict)
    )
    raw_show = _json_load(row[7], [])
    raw_silent = _json_load(row[8], [])
    return SceneBeatSheet(
        workspace_id=row[0],
        project_id=row[1],
        id=row[2],
        plan_id=row[3],
        branch_id=row[4],
        opening_bridge=row[5] or "",
        beats=beats,
        show_details=tuple(str(x) for x in raw_show) if isinstance(raw_show, list) else (),
        keep_silent=tuple(str(x) for x in raw_silent) if isinstance(raw_silent, list) else (),
        updated_by=row[9],
        created_at=row[10],
        updated_at=row[11],
    )


_PROFILE_COLS = (
    "workspace_id, project_id, id, entity_id, branch_id, applies_from, applies_until, "
    "speech_rules, updated_by, created_at, updated_at"
)
_SAMPLE_COLS = (
    "workspace_id, project_id, id, entity_id, branch_id, line, register_tag, "
    "partner_entity_id, note, origin, status, pinned, source_text_id, version_id, "
    "created_by, created_at"
)
_BEAT_COLS = (
    "workspace_id, project_id, id, plan_id, branch_id, opening_bridge, beats, "
    "show_details, keep_silent, updated_by, created_at, updated_at"
)


class PostgresCharacterVoiceStore:
    def __init__(self, session_factory: Any) -> None:
        self._factory = session_factory

    async def list_profiles(
        self, workspace_id: str, project_id: str, *, entity_id: str | None = None
    ) -> list[CharacterVoiceProfile]:
        clauses = ["workspace_id = :w", "project_id = :p"]
        params: dict[str, Any] = {"w": workspace_id, "p": project_id}
        if entity_id is not None:
            clauses.append("entity_id = :e")
            params["e"] = entity_id
        sql = (
            f"SELECT {_PROFILE_COLS} FROM character_voices WHERE {' AND '.join(clauses)} "
            "ORDER BY updated_at DESC, id ASC"
        )
        async with session_scope(self._factory) as db:
            rows = (await db.execute(text(sql), params)).all()
        return [_row_profile(r) for r in rows]

    async def list_profiles_for_entities(
        self, workspace_id: str, project_id: str, entity_ids: list[str]
    ) -> dict[str, list[CharacterVoiceProfile]]:
        ids = list(dict.fromkeys(entity_ids))
        if not ids:
            return {}
        async with session_scope(self._factory) as db:
            rows = (
                await db.execute(
                    text(
                        f"SELECT {_PROFILE_COLS} FROM character_voices "
                        "WHERE workspace_id = :w AND project_id = :p AND entity_id = ANY(:eids) "
                        "ORDER BY updated_at DESC, id ASC"
                    ),
                    {"w": workspace_id, "p": project_id, "eids": ids},
                )
            ).all()
        grouped: dict[str, list[CharacterVoiceProfile]] = {}
        for r in rows:
            p = _row_profile(r)
            grouped.setdefault(p.entity_id, []).append(p)
        return grouped

    async def upsert_profile(self, profile: CharacterVoiceProfile) -> None:
        branch_id = _norm_branch(profile.branch_id)
        async with session_scope(self._factory) as db:
            # Never overwrite branch_id or entity_id on conflict so branch edits stay isolated.
            await db.execute(
                text(
                    """
                    INSERT INTO character_voices (
                        workspace_id, project_id, id, entity_id, branch_id,
                        applies_from, applies_until, speech_rules, updated_by,
                        created_at, updated_at
                    ) VALUES (
                        :w, :p, :id, :e, :b, :af, :au, CAST(:rules AS jsonb),
                        :by, :cat, :uat
                    )
                    ON CONFLICT (workspace_id, project_id, id) DO UPDATE SET
                        applies_from = EXCLUDED.applies_from,
                        applies_until = EXCLUDED.applies_until,
                        speech_rules = EXCLUDED.speech_rules,
                        updated_by = EXCLUDED.updated_by,
                        updated_at = EXCLUDED.updated_at
                    """
                ),
                {
                    "w": profile.workspace_id,
                    "p": profile.project_id,
                    "id": profile.id,
                    "e": profile.entity_id,
                    "b": branch_id,
                    "af": profile.applies_from,
                    "au": profile.applies_until,
                    "rules": json.dumps(profile.speech_rules.as_dict(), ensure_ascii=False),
                    "by": profile.updated_by,
                    "cat": profile.created_at,
                    "uat": profile.updated_at,
                },
            )

    async def delete_profile(self, workspace_id: str, project_id: str, profile_id: str) -> bool:
        async with session_scope(self._factory) as db:
            res = await db.execute(
                text(
                    "DELETE FROM character_voices WHERE workspace_id = :w "
                    "AND project_id = :p AND id = :id"
                ),
                {"w": workspace_id, "p": project_id, "id": profile_id},
            )
            return bool(getattr(res, "rowcount", 0))

    async def list_samples(
        self,
        workspace_id: str,
        project_id: str,
        *,
        entity_id: str | None = None,
        status: SampleStatus | None = None,
    ) -> list[CharacterVoiceSample]:
        clauses = ["workspace_id = :w", "project_id = :p"]
        params: dict[str, Any] = {"w": workspace_id, "p": project_id}
        if entity_id is not None:
            clauses.append("entity_id = :e")
            params["e"] = entity_id
        if status is not None:
            clauses.append("status = :s")
            params["s"] = status.value
        sql = (
            f"SELECT {_SAMPLE_COLS} FROM character_voice_samples WHERE {' AND '.join(clauses)} "
            "ORDER BY pinned DESC, created_at DESC, id ASC"
        )
        async with session_scope(self._factory) as db:
            rows = (await db.execute(text(sql), params)).all()
        return [_row_sample(r) for r in rows]

    async def list_samples_for_entities(
        self,
        workspace_id: str,
        project_id: str,
        entity_ids: list[str],
        *,
        status: SampleStatus | None = None,
    ) -> dict[str, list[CharacterVoiceSample]]:
        ids = list(dict.fromkeys(entity_ids))
        if not ids:
            return {}
        clauses = ["workspace_id = :w", "project_id = :p", "entity_id = ANY(:eids)"]
        params: dict[str, Any] = {"w": workspace_id, "p": project_id, "eids": ids}
        if status is not None:
            clauses.append("status = :s")
            params["s"] = status.value
        async with session_scope(self._factory) as db:
            rows = (
                await db.execute(
                    text(
                        f"SELECT {_SAMPLE_COLS} FROM character_voice_samples "
                        f"WHERE {' AND '.join(clauses)} "
                        "ORDER BY pinned DESC, created_at DESC, id ASC"
                    ),
                    params,
                )
            ).all()
        grouped: dict[str, list[CharacterVoiceSample]] = {}
        for r in rows:
            s = _row_sample(r)
            grouped.setdefault(s.entity_id, []).append(s)
        return grouped

    async def get_sample(
        self, workspace_id: str, project_id: str, sample_id: str
    ) -> CharacterVoiceSample | None:
        async with session_scope(self._factory) as db:
            row = (
                await db.execute(
                    text(
                        f"SELECT {_SAMPLE_COLS} FROM character_voice_samples "
                        "WHERE workspace_id = :w AND project_id = :p AND id = :id"
                    ),
                    {"w": workspace_id, "p": project_id, "id": sample_id},
                )
            ).first()
        return _row_sample(row) if row is not None else None

    async def save_sample(self, sample: CharacterVoiceSample) -> None:
        branch_id = _norm_branch(sample.branch_id)
        async with session_scope(self._factory) as db:
            await db.execute(
                text(
                    """
                    INSERT INTO character_voice_samples (
                        workspace_id, project_id, id, entity_id, branch_id, line,
                        register_tag, partner_entity_id, note, origin, status, pinned,
                        source_text_id, version_id, created_by, created_at
                    ) VALUES (
                        :w, :p, :id, :e, :b, :line, :reg, :partner, :note, :origin,
                        :status, :pinned, :src, :ver, :by, :cat
                    )
                    ON CONFLICT (workspace_id, project_id, id) DO UPDATE SET
                        line = EXCLUDED.line,
                        register_tag = EXCLUDED.register_tag,
                        partner_entity_id = EXCLUDED.partner_entity_id,
                        note = EXCLUDED.note,
                        status = EXCLUDED.status,
                        pinned = EXCLUDED.pinned
                    """
                ),
                {
                    "w": sample.workspace_id,
                    "p": sample.project_id,
                    "id": sample.id,
                    "e": sample.entity_id,
                    "b": branch_id,
                    "line": sample.line,
                    "reg": sample.register_tag,
                    "partner": sample.partner_entity_id,
                    "note": sample.note,
                    "origin": sample.origin.value,
                    "status": sample.status.value,
                    "pinned": sample.pinned,
                    "src": sample.source_text_id,
                    "ver": sample.version_id,
                    "by": sample.created_by,
                    "cat": sample.created_at,
                },
            )

    async def delete_sample(self, workspace_id: str, project_id: str, sample_id: str) -> bool:
        async with session_scope(self._factory) as db:
            res = await db.execute(
                text(
                    "DELETE FROM character_voice_samples WHERE workspace_id = :w "
                    "AND project_id = :p AND id = :id"
                ),
                {"w": workspace_id, "p": project_id, "id": sample_id},
            )
            return bool(getattr(res, "rowcount", 0))

    async def get_beat_sheet(
        self, workspace_id: str, project_id: str, plan_id: str, *, branch_id: str | None = None
    ) -> SceneBeatSheet | None:
        norm_branch = _norm_branch(branch_id)
        async with session_scope(self._factory) as db:
            row = (
                await db.execute(
                    text(
                        f"SELECT {_BEAT_COLS} FROM scene_beat_sheets "
                        "WHERE workspace_id = :w AND project_id = :p AND plan_id = :plan "
                        "AND branch_id IS NOT DISTINCT FROM :b LIMIT 1"
                    ),
                    {"w": workspace_id, "p": project_id, "plan": plan_id, "b": norm_branch},
                )
            ).first()
            if row is None and norm_branch is not None:
                row = (
                    await db.execute(
                        text(
                            f"SELECT {_BEAT_COLS} FROM scene_beat_sheets "
                            "WHERE workspace_id = :w AND project_id = :p AND plan_id = :plan "
                            "AND branch_id IS NULL LIMIT 1"
                        ),
                        {"w": workspace_id, "p": project_id, "plan": plan_id},
                    )
                ).first()
        return _row_beat_sheet(row) if row is not None else None

    async def list_beat_sheets(self, workspace_id: str, project_id: str) -> list[SceneBeatSheet]:
        async with session_scope(self._factory) as db:
            rows = (
                await db.execute(
                    text(
                        f"SELECT {_BEAT_COLS} FROM scene_beat_sheets "
                        "WHERE workspace_id = :w AND project_id = :p "
                        "ORDER BY plan_id, COALESCE(branch_id, ''), id"
                    ),
                    {"w": workspace_id, "p": project_id},
                )
            ).all()
        return [_row_beat_sheet(r) for r in rows]

    async def upsert_beat_sheet(self, sheet: SceneBeatSheet) -> None:
        branch_id = _norm_branch(sheet.branch_id)
        params = {
            "w": sheet.workspace_id,
            "p": sheet.project_id,
            "id": sheet.id,
            "plan": sheet.plan_id,
            "b": branch_id,
            "bridge": sheet.opening_bridge,
            "beats": json.dumps([b.as_dict() for b in sheet.beats], ensure_ascii=False),
            "show": json.dumps(list(sheet.show_details), ensure_ascii=False),
            "silent": json.dumps(list(sheet.keep_silent), ensure_ascii=False),
            "by": sheet.updated_by,
            "cat": sheet.created_at,
            "uat": sheet.updated_at,
        }
        async with session_scope(self._factory) as db:
            await db.execute(
                text(
                    """
                    INSERT INTO scene_beat_sheets (
                        workspace_id, project_id, id, plan_id, branch_id,
                        opening_bridge, beats, show_details, keep_silent,
                        updated_by, created_at, updated_at
                    ) VALUES (
                        :w, :p, :id, :plan, :b, :bridge,
                        CAST(:beats AS jsonb), CAST(:show AS jsonb), CAST(:silent AS jsonb),
                        :by, :cat, :uat
                    )
                    ON CONFLICT (workspace_id, project_id, plan_id, COALESCE(branch_id, ''))
                    DO UPDATE SET
                        opening_bridge = EXCLUDED.opening_bridge,
                        beats = EXCLUDED.beats,
                        show_details = EXCLUDED.show_details,
                        keep_silent = EXCLUDED.keep_silent,
                        updated_by = EXCLUDED.updated_by,
                        updated_at = EXCLUDED.updated_at
                    """
                ),
                params,
            )

    async def delete_beat_sheet(
        self, workspace_id: str, project_id: str, plan_id: str, *, branch_id: str | None = None
    ) -> bool:
        norm_branch = _norm_branch(branch_id)
        async with session_scope(self._factory) as db:
            res = await db.execute(
                text(
                    "DELETE FROM scene_beat_sheets WHERE workspace_id = :w "
                    "AND project_id = :p AND plan_id = :plan "
                    "AND branch_id IS NOT DISTINCT FROM :b"
                ),
                {"w": workspace_id, "p": project_id, "plan": plan_id, "b": norm_branch},
            )
            return bool(getattr(res, "rowcount", 0))


class InMemoryCharacterVoiceStore:
    """Hermetic in-memory store mirroring ``PostgresCharacterVoiceStore``."""

    def __init__(self) -> None:
        self._profiles: dict[tuple[str, str, str], CharacterVoiceProfile] = {}
        self._samples: dict[tuple[str, str, str], CharacterVoiceSample] = {}
        self._beats: dict[tuple[str, str, str, str | None], SceneBeatSheet] = {}

    async def list_profiles(
        self, workspace_id: str, project_id: str, *, entity_id: str | None = None
    ) -> list[CharacterVoiceProfile]:
        found = [
            p
            for (w, p_id, _), p in self._profiles.items()
            if w == workspace_id
            and p_id == project_id
            and (entity_id is None or p.entity_id == entity_id)
        ]
        # Mirror SQL ORDER BY updated_at DESC, id ASC.
        found.sort(key=lambda p: p.id)
        found.sort(key=lambda p: p.updated_at, reverse=True)
        return found

    async def list_profiles_for_entities(
        self, workspace_id: str, project_id: str, entity_ids: list[str]
    ) -> dict[str, list[CharacterVoiceProfile]]:
        id_set = set(entity_ids)
        if not id_set:
            return {}
        found = [
            p
            for (w, p_id, _), p in self._profiles.items()
            if w == workspace_id and p_id == project_id and p.entity_id in id_set
        ]
        found.sort(key=lambda p: p.id)
        found.sort(key=lambda p: p.updated_at, reverse=True)
        grouped: dict[str, list[CharacterVoiceProfile]] = {}
        for p in found:
            grouped.setdefault(p.entity_id, []).append(p)
        return grouped

    async def upsert_profile(self, profile: CharacterVoiceProfile) -> None:
        key = (profile.workspace_id, profile.project_id, profile.id)
        existing = self._profiles.get(key)
        if existing is not None:
            # Mirror Postgres ON CONFLICT: never overwrite entity_id or branch_id.
            self._profiles[key] = replace(
                profile,
                entity_id=existing.entity_id,
                branch_id=existing.branch_id,
                created_at=existing.created_at,
            )
        else:
            self._profiles[key] = replace(profile, branch_id=_norm_branch(profile.branch_id))

    async def delete_profile(self, workspace_id: str, project_id: str, profile_id: str) -> bool:
        return self._profiles.pop((workspace_id, project_id, profile_id), None) is not None

    async def list_samples(
        self,
        workspace_id: str,
        project_id: str,
        *,
        entity_id: str | None = None,
        status: SampleStatus | None = None,
    ) -> list[CharacterVoiceSample]:
        found = [
            s
            for (w, p_id, _), s in self._samples.items()
            if w == workspace_id
            and p_id == project_id
            and (entity_id is None or s.entity_id == entity_id)
            and (status is None or s.status is status)
        ]
        # Mirror SQL ORDER BY pinned DESC, created_at DESC, id ASC.
        found.sort(key=lambda s: s.id)
        found.sort(key=lambda s: (s.pinned, s.created_at), reverse=True)
        return found

    async def list_samples_for_entities(
        self,
        workspace_id: str,
        project_id: str,
        entity_ids: list[str],
        *,
        status: SampleStatus | None = None,
    ) -> dict[str, list[CharacterVoiceSample]]:
        id_set = set(entity_ids)
        if not id_set:
            return {}
        found = [
            s
            for (w, p_id, _), s in self._samples.items()
            if w == workspace_id
            and p_id == project_id
            and s.entity_id in id_set
            and (status is None or s.status is status)
        ]
        found.sort(key=lambda s: s.id)
        found.sort(key=lambda s: (s.pinned, s.created_at), reverse=True)
        grouped: dict[str, list[CharacterVoiceSample]] = {}
        for s in found:
            grouped.setdefault(s.entity_id, []).append(s)
        return grouped

    async def get_sample(
        self, workspace_id: str, project_id: str, sample_id: str
    ) -> CharacterVoiceSample | None:
        return self._samples.get((workspace_id, project_id, sample_id))

    async def save_sample(self, sample: CharacterVoiceSample) -> None:
        self._samples[(sample.workspace_id, sample.project_id, sample.id)] = replace(
            sample, branch_id=_norm_branch(sample.branch_id)
        )

    async def delete_sample(self, workspace_id: str, project_id: str, sample_id: str) -> bool:
        return self._samples.pop((workspace_id, project_id, sample_id), None) is not None

    async def get_beat_sheet(
        self, workspace_id: str, project_id: str, plan_id: str, *, branch_id: str | None = None
    ) -> SceneBeatSheet | None:
        norm_branch = _norm_branch(branch_id)
        sheet = self._beats.get((workspace_id, project_id, plan_id, norm_branch))
        if sheet is None and norm_branch is not None:
            sheet = self._beats.get((workspace_id, project_id, plan_id, None))
        return sheet

    async def list_beat_sheets(self, workspace_id: str, project_id: str) -> list[SceneBeatSheet]:
        found = [
            s
            for (w, p_id, _, _), s in self._beats.items()
            if w == workspace_id and p_id == project_id
        ]
        found.sort(key=lambda s: (s.plan_id, s.branch_id or "", s.id))
        return found

    async def upsert_beat_sheet(self, sheet: SceneBeatSheet) -> None:
        norm_branch = _norm_branch(sheet.branch_id)
        key = (sheet.workspace_id, sheet.project_id, sheet.plan_id, norm_branch)
        existing = self._beats.get(key)
        if existing is not None:
            self._beats[key] = replace(
                sheet, id=existing.id, branch_id=norm_branch, created_at=existing.created_at
            )
        else:
            self._beats[key] = replace(sheet, branch_id=norm_branch)

    async def delete_beat_sheet(
        self, workspace_id: str, project_id: str, plan_id: str, *, branch_id: str | None = None
    ) -> bool:
        return (
            self._beats.pop((workspace_id, project_id, plan_id, _norm_branch(branch_id)), None)
            is not None
        )


__all__ = ["InMemoryCharacterVoiceStore", "PostgresCharacterVoiceStore"]
