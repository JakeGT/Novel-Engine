"""Persisted editable scene beat sheets (ADR-031, WRT-002)."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, replace
from typing import Any

from backend.adapters.system import uuid7
from backend.core.logging import log_event
from backend.domain.ai_routing import ModelRole
from backend.domain.canon.plans import PlanKind
from backend.domain.character_voice import (
    MAX_BEAT_TEXT_CHARS,
    MAX_BEATS_PER_SCENE,
    MAX_REGISTER_TAG_CHARS,
    BeatStatus,
    SceneBeat,
    SceneBeatSheet,
)
from backend.domain.errors import CapabilityUnavailableError, NotFoundError, ValidationError
from backend.domain.identity import AccessScope, utcnow
from backend.domain.prompts import prompt_version
from backend.domain.tenancy import Permission
from backend.services.ai_confirm import build_send_preview, confirm_ai_spend
from backend.services.character_voice_service import SimpleEstimate
from backend.services.provider_route import resolve_provider

logger = logging.getLogger(__name__)

TOKENS_PER_WORD = 4 / 3
BEAT_PLAN_INSTRUCTION_WORDS = 240
BEAT_PLAN_ANSWER_TOKENS = 480


@dataclass(frozen=True)
class BeatSheetGenerateOutcome:
    sheet: SceneBeatSheet
    model: str
    prompt_tokens: int
    completion_tokens: int


def _clean_beats(beats: list[SceneBeat]) -> tuple[SceneBeat, ...]:
    cleaned: list[SceneBeat] = []
    seen_ids: set[str] = set()
    for idx, beat in enumerate(beats[:MAX_BEATS_PER_SCENE], start=1):
        text = beat.text.strip()[:MAX_BEAT_TEXT_CHARS]
        if not text:
            continue
        bid = beat.id.strip()[:80] or f"beat_{idx}"
        while bid in seen_ids:
            # Use the random tail of UUIDv7 (not [:8], which is timestamp_ms >> 16 and repeats for 65.5s).
            bid = f"beat_{uuid7().hex[-12:]}"
        seen_ids.add(bid)
        cleaned.append(
            SceneBeat(
                id=bid,
                text=text,
                speaker_registers={
                    k.strip()[:120]: v.strip()[:MAX_REGISTER_TAG_CHARS]
                    for k, v in list(beat.speaker_registers.items())[:12]
                    if k.strip() and v.strip()
                },
                status=beat.status,
            )
        )
    return tuple(cleaned)


def _clean_list(items: list[str] | None, *, limit: int, max_chars: int = 300) -> tuple[str, ...]:
    return tuple(s.strip()[:max_chars] for s in (items or []) if s and s.strip())[:limit]


class BeatSheetService:
    def __init__(
        self,
        *,
        store: Any,
        reader: Any,
        journal: Any,
        context: Any,
        ai: Any = None,
        settings: Any = None,
        credentials: Any = None,
        usage: Any = None,
        controls: Any = None,
        previews: Any = None,
        tenancy: Any = None,
        model: str | None = None,
        local_mode: bool = False,
    ) -> None:
        self._store = store
        self._reader = reader
        self._journal = journal
        self._context = context
        self._ai = ai
        self._settings = settings
        self._credentials = credentials
        self._usage = usage
        self._controls = controls
        self._previews = previews
        self._tenancy = tenancy
        self._model = model
        self._local_mode = local_mode

    async def _authorize(
        self, scope: AccessScope, workspace_id: str, project_id: str, permission: Permission
    ) -> None:
        if self._local_mode or self._tenancy is None:
            return
        await self._tenancy.require_project(scope, workspace_id, project_id, permission)

    async def _scene(self, workspace_id: str, project_id: str, plan_id: str) -> Any:
        item = await self._reader.get_plan_item(
            workspace_id=workspace_id, project_id=project_id, plan_id=plan_id
        )
        if item is None or not item.is_active:
            raise NotFoundError("That scene was not found.")
        if item.kind is not PlanKind.SCENE:
            raise ValidationError("Beat sheets belong to scenes.")
        return item

    async def _branch_id(self, workspace_id: str, project_id: str) -> str | None:
        branch = await self._journal.working_branch(
            workspace_id=workspace_id, project_id=project_id
        )
        return None if branch.is_root else branch.id

    async def get_sheet(
        self, scope: AccessScope, workspace_id: str, project_id: str, plan_id: str
    ) -> SceneBeatSheet | None:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        await self._scene(workspace_id, project_id, plan_id)
        branch_id = await self._branch_id(workspace_id, project_id)
        return await self._store.get_beat_sheet(  # type: ignore[no-any-return]
            workspace_id, project_id, plan_id, branch_id=branch_id
        )

    async def save_sheet(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        plan_id: str,
        *,
        opening_bridge: str = "",
        beats: list[SceneBeat],
        show_details: list[str] | None = None,
        keep_silent: list[str] | None = None,
    ) -> SceneBeatSheet:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        await self._scene(workspace_id, project_id, plan_id)
        if len(beats) > MAX_BEATS_PER_SCENE:
            raise ValidationError(
                f"Keep a scene beat sheet to at most {MAX_BEATS_PER_SCENE} beats."
            )
        cleaned_beats = _clean_beats(beats)
        branch_id = await self._branch_id(workspace_id, project_id)
        existing = await self._store.get_beat_sheet(
            workspace_id, project_id, plan_id, branch_id=branch_id
        )
        now = utcnow()
        same_branch = (
            existing if (existing is not None and existing.branch_id == branch_id) else None
        )
        sheet = SceneBeatSheet(
            workspace_id=workspace_id,
            project_id=project_id,
            id=same_branch.id if same_branch is not None else f"sbs_{uuid7()}",
            plan_id=plan_id,
            branch_id=branch_id,
            opening_bridge=opening_bridge.strip()[:600],
            beats=cleaned_beats,
            show_details=_clean_list(show_details, limit=10),
            keep_silent=_clean_list(keep_silent, limit=12),
            updated_by=scope.actor_user_id,
            created_at=same_branch.created_at if same_branch is not None else now,
            updated_at=now,
        )
        await self._store.upsert_beat_sheet(sheet)
        return sheet

    async def delete_sheet(
        self, scope: AccessScope, workspace_id: str, project_id: str, plan_id: str
    ) -> None:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        await self._scene(workspace_id, project_id, plan_id)
        branch_id = await self._branch_id(workspace_id, project_id)
        await self._store.delete_beat_sheet(workspace_id, project_id, plan_id, branch_id=branch_id)

    async def mark_beats_drafted(
        self,
        workspace_id: str,
        project_id: str,
        plan_id: str,
        branch_id: str | None,
        beat_ids: tuple[str, ...],
    ) -> SceneBeatSheet | None:
        if not beat_ids:
            return None
        sheet = await self._store.get_beat_sheet(
            workspace_id, project_id, plan_id, branch_id=branch_id
        )
        if sheet is None:
            return None
        targets = set(beat_ids)
        updated_beats = tuple(
            replace(b, status=BeatStatus.DRAFTED) if b.id in targets else b for b in sheet.beats
        )
        updated = replace(
            sheet,
            id=sheet.id if sheet.branch_id == branch_id else f"sbs_{uuid7()}",
            branch_id=branch_id,
            beats=updated_beats,
            updated_at=utcnow(),
        )
        await self._store.upsert_beat_sheet(updated)
        return updated

    async def _prepare_generate(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        plan_id: str,
        *,
        direction: str = "",
    ) -> tuple[Any, SimpleEstimate]:
        context = await self._context.for_scene(scope, workspace_id, project_id, plan_id)
        read_words = context.manifest.words + BEAT_PLAN_INSTRUCTION_WORDS + len(direction.split())
        prompt_tokens = max(
            math.ceil(read_words * TOKENS_PER_WORD),
            math.ceil((len(context.manifest.rendered) + len(direction)) / 4) + 320,
        )
        sending = await build_send_preview(
            self._previews,
            scope,
            workspace_id,
            project_id,
            role=ModelRole.CHECK.value,
            estimated_tokens=prompt_tokens + BEAT_PLAN_ANSWER_TOKENS,
            words=read_words,
        )
        est = SimpleEstimate(
            prompt_tokens=prompt_tokens,
            completion_tokens=BEAT_PLAN_ANSWER_TOKENS,
            context_words=context.manifest.words,
            sending=sending,
        )
        return context, est

    async def estimate_generate(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        plan_id: str,
        *,
        words: int = 800,
        direction: str = "",
    ) -> SimpleEstimate:
        del words
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        _, est = await self._prepare_generate(
            scope, workspace_id, project_id, plan_id, direction=direction
        )
        return est

    async def generate_sheet(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        plan_id: str,
        *,
        words: int = 800,
        direction: str = "",
        save: bool = True,
        confirmed_tokens: int | None = None,
    ) -> BeatSheetGenerateOutcome:
        from backend.services.studio_service import BeatPlan, beat_plan_messages

        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        if self._ai is None:
            raise CapabilityUnavailableError("No language model is configured for beat planning.")
        context, est = await self._prepare_generate(
            scope, workspace_id, project_id, plan_id, direction=direction
        )
        await confirm_ai_spend(
            controls=self._controls,
            workspace_id=workspace_id,
            project_id=project_id,
            estimated_tokens=est.total,
            confirmed_tokens=confirmed_tokens,
            sending=est.sending,
            doing="Generating scene beat sheet",
        )
        pov = None
        if context.point_of_view:
            entity = await self._reader.get_entity(
                workspace_id=workspace_id, project_id=project_id, entity_id=context.point_of_view
            )
            pov = entity.name if entity is not None else None
        msgs = beat_plan_messages(context.manifest.rendered, words, direction, pov)
        _, api_key, base_url, sink = await resolve_provider(
            settings=self._settings,
            credentials=self._credentials,
            usage=self._usage,
            scope=scope,
            estimated_tokens=est.total,
            role=ModelRole.CHECK,
        )
        res = await self._ai.generate_structured(
            messages=msgs,
            response_format=BeatPlan,
            model=self._model,
            api_key=api_key,
            base_url=base_url,
        )
        await sink(res.usage, res.model)
        log_event(
            logger,
            "beat_sheet.generated",
            prompt_version=prompt_version("scene-beat-plan"),
            beats=len(res.parsed.beats),
        )
        parsed = res.parsed
        register_hints = parsed.beat_registers or []
        raw_beats = [
            SceneBeat(
                id=f"beat_{idx}",
                text=text.strip()[:MAX_BEAT_TEXT_CHARS],
                speaker_registers=(
                    dict(register_hints[idx - 1])
                    if idx - 1 < len(register_hints) and isinstance(register_hints[idx - 1], dict)
                    else {}
                ),
                status=BeatStatus.PLANNED,
            )
            for idx, text in enumerate(parsed.beats[:MAX_BEATS_PER_SCENE], start=1)
            if text.strip()
        ]
        if save:
            sheet = await self.save_sheet(
                scope,
                workspace_id,
                project_id,
                plan_id,
                opening_bridge=parsed.opening_bridge,
                beats=raw_beats,
                show_details=list(parsed.show_details),
                keep_silent=list(parsed.keep_silent),
            )
        else:
            branch_id = await self._branch_id(workspace_id, project_id)
            now = utcnow()
            sheet = SceneBeatSheet(
                workspace_id=workspace_id,
                project_id=project_id,
                id=f"sbs_{uuid7()}",
                plan_id=plan_id,
                branch_id=branch_id,
                opening_bridge=parsed.opening_bridge.strip()[:600],
                beats=_clean_beats(raw_beats),
                show_details=_clean_list(list(parsed.show_details), limit=10),
                keep_silent=_clean_list(list(parsed.keep_silent), limit=12),
                updated_by=scope.actor_user_id,
                created_at=now,
                updated_at=now,
            )
        return BeatSheetGenerateOutcome(
            sheet=sheet,
            model=res.model,
            prompt_tokens=res.usage.prompt_tokens,
            completion_tokens=res.usage.completion_tokens,
        )


__all__ = ["BeatSheetGenerateOutcome", "BeatSheetService"]
