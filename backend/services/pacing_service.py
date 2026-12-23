"""Book pacing & reverse-outline service plus opt-in Plan-vs-Prose Drift check (ADR-031, WRT-004)."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.core.logging import log_event
from backend.domain.ai_routing import ModelRole
from backend.domain.canon.plans import PlanItem, PlanKind
from backend.domain.comments import CommentStatus, CommentTargetKind
from backend.domain.errors import NotFoundError, ValidationError
from backend.domain.identity import AccessScope
from backend.domain.knowledge import reading_order
from backend.domain.pacing import BookPacingReport, PacingSceneInput, analyze_book_pacing
from backend.domain.prompts import prompt_version
from backend.domain.scene_intent import intent_sentences, scene_intent
from backend.domain.tenancy import Permission
from backend.domain.tk_markers import strip_story_marks
from backend.domain.usage_controls import NeedsConfirmation
from backend.services.provider_route import resolve_provider
from backend.services.send_preview import ask_before_sending, with_preview

logger = logging.getLogger(__name__)

MAX_DRIFT_SCENES = 40
TOKENS_PER_WORD = 4 / 3
DRIFT_ANSWER_TOKENS = 900


class PlanDriftFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scene_number: int = Field(ge=1)
    scene_title: str = Field(min_length=1, max_length=200)
    plan_id: str = Field(min_length=1, max_length=200)
    kind: Literal[
        "missing_goal",
        "outcome_changed",
        "thread_step_missed",
        "summary_diverged",
        "aligned",
    ]
    severity: Literal["info", "warn"] = "warn"
    message: str = Field(min_length=1, max_length=800)
    suggestion: str = Field(default="", max_length=600)


class PlanDriftResult(BaseModel):
    """Structured output for ``check-plan-drift/1``."""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=1, max_length=1200)
    findings: list[PlanDriftFinding] = Field(default_factory=list, max_length=60)


def plan_drift_messages(*, scene_blocks: list[str]) -> list[dict[str, str]]:
    """Build prompt messages for ``check-plan-drift/1``."""
    system = (
        "You are a structural developmental editor comparing an author's story plan "
        "(each scene's planned summary, goal/obstacle/outcome intent, and thread steps) "
        "against what is actually written on the page. "
        "Report meaningful drift clearly and neutrally — never rewrite prose and never treat "
        "intentional improvements as errors. Suggest whether to update the plan card or adjust "
        "the scene."
    )
    user = (
        "Compare each planned scene below against its written reality and return only meaningful "
        "plan-vs-prose drift findings (omit scenes that already match their plan cleanly, or note "
        "briefly in summary):\n\n" + "\n\n---\n\n".join(scene_blocks)
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


@dataclass(frozen=True)
class PlanDriftEstimate:
    scenes_included: int
    prompt_tokens: int
    completion_tokens: int
    context_words: int
    sending: Any = None

    @property
    def total(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass(frozen=True)
class PlanDriftOutcome:
    model: str
    prompt_version: str
    scenes_checked: int
    report: PlanDriftResult


class PacingService:
    """Zero-token Book Pacing & Reverse-Outline analyzer plus opt-in Plan Drift check."""

    def __init__(
        self,
        *,
        reader: Any,
        journal: Any,
        studio_store: Any,
        sources: Any,
        comment_store: Any = None,
        scene_summaries: Any = None,
        ai: Any = None,
        settings: Any = None,
        credentials: Any = None,
        usage: Any = None,
        controls: Any = None,
        previews: Any = None,
        tenancy: Any = None,
        model: str = "",
        local_mode: bool = False,
    ) -> None:
        self._reader = reader
        self._journal = journal
        self._studio_store = studio_store
        self._sources = sources
        self._comment_store = comment_store
        self._scene_summaries = scene_summaries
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

    async def _collect_scenes(
        self, workspace_id: str, project_id: str
    ) -> tuple[
        list[PlanItem], dict[str, PlanItem], dict[str, str], dict[str, str], list[PacingSceneInput]
    ]:
        branch = await self._journal.working_branch(
            workspace_id=workspace_id, project_id=project_id
        )
        branch_id = None if branch.is_root else branch.id

        plan_items = await self._reader.list_plan_items(
            workspace_id=workspace_id, project_id=project_id
        )
        plan_by_id = {item.id: item for item in plan_items}
        ordered_scenes = reading_order(plan_items)

        entities = await self._reader.list_entities(
            workspace_id=workspace_id, project_id=project_id, include_retired=True, limit=1000
        )
        entity_names = {e.id: e.name for e in entities}

        manuscripts = dict(
            await self._studio_store.manuscripts_for(
                workspace_id=workspace_id, project_id=project_id, branch_id=branch.id
            )
        )

        # Kept scene summaries (if SceneSummaryService is wired)
        kept_summaries: dict[str, str] = {}
        if self._scene_summaries is not None and manuscripts:
            try:
                found = await self._scene_summaries.kept_for(
                    workspace_id, project_id, list(manuscripts.values())
                )
                kept_summaries = {sid: s.body for sid, s in found.items() if getattr(s, "body", "")}
            except Exception:  # noqa: BLE001
                kept_summaries = {}

        # Open comment counts per scene
        open_comments_by_scene: dict[str, int] = {}
        if self._comment_store is not None:
            comments = await self._comment_store.list_comments(
                workspace_id,
                project_id,
                target_kind=CommentTargetKind.SCENE,
                branch_id=branch_id,
            )
            for c in comments:
                if c.status is CommentStatus.OPEN:
                    open_comments_by_scene[c.target_id] = (
                        open_comments_by_scene.get(c.target_id, 0) + 1
                    )

        def _ancestors(scene: PlanItem) -> tuple[PlanItem | None, PlanItem | None]:
            arc: PlanItem | None = None
            beat: PlanItem | None = None
            seen: set[str] = set()
            pid = scene.parent_id
            while pid and pid not in seen:
                seen.add(pid)
                parent = plan_by_id.get(pid)
                if parent is None:
                    break
                if parent.kind is PlanKind.BEAT and beat is None:
                    beat = parent
                elif parent.kind is PlanKind.ARC and arc is None:
                    arc = parent
                pid = parent.parent_id
            return arc, beat

        inputs: list[PacingSceneInput] = []
        prose_by_scene: dict[str, str] = {}
        for scene in ordered_scenes:
            arc, beat = _ancestors(scene)
            pov_id = next(iter(scene.refs_as("point_of_view")), None)
            pov_name = entity_names.get(pov_id, pov_id) if pov_id else None
            source_id = manuscripts.get(scene.id)
            written_text = ""
            open_checks = 0
            if source_id:
                try:
                    _, current, _ = await self._sources.version(workspace_id, project_id, source_id)
                    written_text = current.content or ""
                    prose_by_scene[scene.id] = written_text
                    findings = await self._studio_store.findings(
                        workspace_id=workspace_id,
                        project_id=project_id,
                        target_kind="version",
                        target_id=current.id,
                    )
                    open_checks = len(findings)
                except NotFoundError:
                    written_text = ""
            written_summary = kept_summaries.get(source_id or "", "")
            inputs.append(
                PacingSceneInput(
                    plan_id=scene.id,
                    title=scene.title,
                    arc_id=arc.id if arc else None,
                    arc_title=arc.title if arc else None,
                    beat_id=beat.id if beat else None,
                    beat_title=beat.title if beat else None,
                    pov_entity_id=pov_id,
                    pov_name=pov_name,
                    planned_summary=scene.summary or "",
                    intent=scene_intent(scene.details),
                    written_text=written_text,
                    written_summary=written_summary,
                    open_comments=open_comments_by_scene.get(scene.id, 0),
                    open_checks=open_checks,
                )
            )
        return ordered_scenes, plan_by_id, entity_names, prose_by_scene, inputs

    async def book_pacing(
        self, scope: AccessScope, workspace_id: str, project_id: str
    ) -> BookPacingReport:
        """Compute zero-token pacing metrics and reverse outline for the active branch."""
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        _, _, _, _, inputs = await self._collect_scenes(workspace_id, project_id)
        return analyze_book_pacing(inputs)

    async def _build_drift_blocks(
        self,
        workspace_id: str,
        project_id: str,
        *,
        plan_ids: list[str] | None = None,
    ) -> tuple[list[str], int]:
        (
            ordered_scenes,
            plan_by_id,
            entity_names,
            prose_by_scene,
            inputs,
        ) = await self._collect_scenes(workspace_id, project_id)
        wanted = set(plan_ids) if plan_ids else None
        blocks: list[str] = []
        for idx, (scene, p_input) in enumerate(zip(ordered_scenes, inputs, strict=True), start=1):
            if wanted is not None and scene.id not in wanted:
                continue
            raw_prose = prose_by_scene.get(scene.id, "").strip()
            if not raw_prose:
                continue
            if len(blocks) >= MAX_DRIFT_SCENES:
                break
            lines = [f"Scene {idx} (plan_id={scene.id}): {scene.title}"]
            if p_input.pov_name:
                lines.append(f"POV: {p_input.pov_name}")
            if scene.summary:
                lines.append(f"Planned summary: {scene.summary.strip()}")
            if p_input.intent is not None:
                lines.append(
                    "Planned intent: " + intent_sentences(p_input.intent, p_input.pov_name)
                )
            for label, ids in (
                ("Sets up threads", scene.sets_up),
                ("Pays off threads", scene.pays_off),
            ):
                if ids:
                    titles = [
                        plan_by_id[tid].title if tid in plan_by_id else entity_names.get(tid, tid)
                        for tid in ids
                    ]
                    lines.append(f"{label}: {', '.join(titles)}")
            if p_input.written_summary:
                lines.append(f"Kept scene summary: {p_input.written_summary}")
            plain = strip_story_marks(raw_prose)
            excerpt = plain[:1800] + ("…" if len(plain) > 1800 else "")
            lines.append(f"Written prose excerpt:\n{excerpt}")
            blocks.append("\n".join(lines))
        return blocks, len(blocks)

    async def estimate_plan_drift(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        plan_ids: list[str] | None = None,
    ) -> PlanDriftEstimate:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        blocks, count = await self._build_drift_blocks(workspace_id, project_id, plan_ids=plan_ids)
        msgs = plan_drift_messages(scene_blocks=blocks)
        words = sum(len(m["content"].split()) for m in msgs)
        prompt_tokens = math.ceil(words * TOKENS_PER_WORD)
        sending = None
        if self._previews is not None:
            from backend.domain.context_parts import MediaLimits

            sending = await self._previews.preview(
                scope,
                workspace_id,
                words=words,
                estimated_tokens=prompt_tokens + DRIFT_ANSWER_TOKENS,
                media=[],
                limits=MediaLimits(),
                role="check",
                project_id=project_id,
            )
        return PlanDriftEstimate(
            scenes_included=count,
            prompt_tokens=prompt_tokens,
            completion_tokens=DRIFT_ANSWER_TOKENS,
            context_words=words,
            sending=sending,
        )

    async def check_plan_drift(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        plan_ids: list[str] | None = None,
        confirmed_tokens: int | None = None,
    ) -> PlanDriftOutcome:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        if self._ai is None:
            raise ValidationError("The assistant is not configured for plan drift checks.")
        est = await self.estimate_plan_drift(scope, workspace_id, project_id, plan_ids=plan_ids)
        if est.scenes_included == 0:
            raise ValidationError("No written scenes found to compare against the story plan.")
        doing = "Checking story plan against written scenes"
        if self._controls is not None:
            try:
                await self._controls.confirm(
                    workspace_id,
                    project_id,
                    estimated_tokens=est.total,
                    confirmed_tokens=confirmed_tokens,
                    doing=doing,
                )
            except NeedsConfirmation as asked:
                raise with_preview(asked, est.sending) from None
        if est.sending is not None:
            ask_before_sending(
                est.sending,
                estimated_tokens=est.total,
                confirmed_tokens=confirmed_tokens,
                threshold=None,
                doing=doing,
            )
        blocks, count = await self._build_drift_blocks(workspace_id, project_id, plan_ids=plan_ids)
        msgs = plan_drift_messages(scene_blocks=blocks)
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
            response_format=PlanDriftResult,
            model=self._model,
            api_key=api_key,
            base_url=base_url,
        )
        await sink(res.usage, res.model)
        pver = prompt_version("check-plan-drift")
        log_event(
            logger,
            "pacing.plan_drift",
            prompt_version=pver,
            scenes=count,
            findings=len(res.parsed.findings),
        )
        return PlanDriftOutcome(
            model=res.model,
            prompt_version=pver,
            scenes_checked=count,
            report=res.parsed,
        )


__all__ = [
    "MAX_DRIFT_SCENES",
    "PacingService",
    "PlanDriftEstimate",
    "PlanDriftFinding",
    "PlanDriftOutcome",
    "PlanDriftResult",
    "plan_drift_messages",
]
