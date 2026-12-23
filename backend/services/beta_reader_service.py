"""Spoiler-free Simulated Beta Reader application service (ADR-031, WRT-005).

Executes a cancellable, cost-estimated background job that walks written scenes in
reading order ($1 \\dots N$). For each scene $i$, the model receives ONLY
``BetaSceneInput`` (stripped plain prose of scene $i$ plus the reader's own rolling
``ReaderMentalModel`` built from scenes $1 \\dots i-1$). Canon facts, secrets,
character beliefs, plan summaries, story rules, and scenes $> i$ are strictly
excluded during the reading pass.

After all scenes finish, a single post-run call (``beta-reader-takeaway/1``) compares
the Beta Reader's final mental model and predictions against the author's planned
``reader_journey`` reveals and unrevealed secrets to surface Missed Reveals and
Telegraphed Twists.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, replace
from typing import Any, Literal

from backend.adapters.system import uuid7
from backend.core.logging import log_event
from backend.domain.ai_routing import ModelRole
from backend.domain.beta_reader import (
    BETA_READER_JOB,
    MAX_BETA_SCENES,
    MAX_CUSTOM_LENS_LEN,
    BetaLens,
    BetaReaderNote,
    BetaReaderRun,
    BetaSceneInput,
    BetaSceneReaction,
    BetaTakeawayReport,
    ReaderMentalModel,
    beta_reader_scene_messages,
    beta_reader_takeaway_messages,
)
from backend.domain.branching import working_in
from backend.domain.canon.assertions import FactStatus, FactVisibility
from backend.domain.canon.plans import PlanItem, PlanKind
from backend.domain.errors import NotFoundError, ValidationError
from backend.domain.identity import AccessScope, utcnow
from backend.domain.jobs import Job, JobCancelled
from backend.domain.knowledge import reader_journey, reading_order
from backend.domain.prompts import prompt_version
from backend.domain.tenancy import Permission
from backend.domain.tk_markers import strip_story_marks
from backend.domain.usage_controls import NeedsConfirmation
from backend.services.job_runner import JobContext, JobSubmission, request_fingerprint
from backend.services.provider_route import resolve_provider
from backend.services.send_preview import ask_before_sending, with_preview

logger = logging.getLogger(__name__)

TOKENS_PER_WORD = 4 / 3
SCENE_REACTION_TOKENS = 650
TAKEAWAY_TOKENS = 750
BetaScopeKind = Literal["whole", "arc", "beat", "range"]


@dataclass(frozen=True)
class _ResolvedScene:
    plan_id: str
    scene_number: int
    title: str
    source_id: str
    version_id: str
    plain_prose: str
    words: int


@dataclass(frozen=True)
class BetaReaderEstimate:
    scope_kind: BetaScopeKind
    scope_id: str | None
    scenes_total: int
    written_scenes: int
    words: int
    prompt_tokens: int
    completion_tokens: int
    sending: Any = None

    @property
    def total(self) -> int:
        return self.prompt_tokens + self.completion_tokens


def _format_fact_label(fact: Any, entity_names: dict[str, str]) -> str:
    prop = fact.proposition
    subj = entity_names.get(prop.subject_id, prop.subject_id)
    obj = prop.object
    if hasattr(obj, "entity_id"):
        obj_text = entity_names.get(obj.entity_id, obj.entity_id)
    else:
        obj_text = str(getattr(obj, "value", obj))
    return f"{subj} {prop.predicate.replace('_', ' ').lower()} {obj_text}"


class BetaReaderService:
    def __init__(
        self,
        *,
        store: Any,
        reader: Any,
        journal: Any,
        studio_store: Any,
        sources: Any,
        runner: Any,
        ai: Any,
        settings: Any = None,
        credentials: Any = None,
        usage: Any = None,
        controls: Any = None,
        previews: Any = None,
        tenancy: Any = None,
        model: str = "",
        local_mode: bool = False,
    ) -> None:
        self._store = store
        self._reader = reader
        self._journal = journal
        self._studio_store = studio_store
        self._sources = sources
        self._runner = runner
        self._ai = ai
        self._settings = settings
        self._credentials = credentials
        self._usage = usage
        self._controls = controls
        self._previews = previews
        self._tenancy = tenancy
        self._model = model
        self._local_mode = local_mode

    def register_jobs(self) -> None:
        if self._runner is not None:
            self._runner.register(BETA_READER_JOB, self.run, keeps_partial=True)

    async def _authorize(
        self, scope: AccessScope, workspace_id: str, project_id: str, permission: Permission
    ) -> None:
        if self._local_mode or self._tenancy is None:
            return
        await self._tenancy.require_project(scope, workspace_id, project_id, permission)

    async def _resolve_scope_scenes(
        self,
        workspace_id: str,
        project_id: str,
        *,
        scope_kind: BetaScopeKind = "whole",
        scope_id: str | None = None,
        start_scene: int | None = None,
        end_scene: int | None = None,
    ) -> tuple[list[PlanItem], list[_ResolvedScene]]:
        branch = await self._journal.working_branch(
            workspace_id=workspace_id, project_id=project_id
        )
        items = await self._reader.list_plan_items(workspace_id=workspace_id, project_id=project_id)
        order = reading_order(items)
        parents = {item.id: item.parent_id for item in items}

        def _under(scene: PlanItem, ancestor_id: str) -> bool:
            seen: set[str] = set()
            pid = scene.parent_id
            while pid and pid not in seen:
                if pid == ancestor_id:
                    return True
                seen.add(pid)
                pid = parents.get(pid)
            return False

        selected_plan: list[tuple[int, PlanItem]] = list(enumerate(order, start=1))
        if scope_kind in ("arc", "beat"):
            if not scope_id:
                raise ValidationError(f"Choose which {scope_kind} the beta reader should read.")
            item = next((i for i in items if i.id == scope_id and i.is_active), None)
            if item is None:
                raise NotFoundError("That part of the plan was not found.")
            if item.kind is PlanKind.SCENE:
                selected_plan = [(n, s) for n, s in selected_plan if s.id == item.id]
            else:
                selected_plan = [(n, s) for n, s in selected_plan if _under(s, item.id)]
        elif scope_kind == "range":
            lo = max(1, start_scene or 1)
            hi = end_scene if end_scene is not None else len(order)
            if hi < lo:
                raise ValidationError("End scene must be at or after start scene.")
            selected_plan = [(n, s) for n, s in selected_plan if lo <= n <= hi]

        manuscripts = dict(
            await self._studio_store.manuscripts_for(
                workspace_id=workspace_id, project_id=project_id, branch_id=branch.id
            )
        )
        written: list[_ResolvedScene] = []
        for s_num, scene in selected_plan:
            source_id = manuscripts.get(scene.id)
            if not source_id:
                continue
            try:
                _, current, _ = await self._sources.version(workspace_id, project_id, source_id)
            except NotFoundError:
                continue
            plain = strip_story_marks(current.content or "").strip()
            if not plain:
                continue
            written.append(
                _ResolvedScene(
                    plan_id=scene.id,
                    scene_number=s_num,
                    title=scene.title,
                    source_id=source_id,
                    version_id=current.id,
                    plain_prose=plain,
                    words=len(plain.split()),
                )
            )
        return [s for _, s in selected_plan], written

    async def estimate(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        scope_kind: BetaScopeKind = "whole",
        scope_id: str | None = None,
        start_scene: int | None = None,
        end_scene: int | None = None,
        lens: BetaLens = BetaLens.GENERAL,
        custom_lens: str = "",
    ) -> BetaReaderEstimate:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        _ = lens
        if len(custom_lens) > MAX_CUSTOM_LENS_LEN:
            raise ValidationError(
                f"Keep custom reader notes under {MAX_CUSTOM_LENS_LEN} characters."
            )
        selected_plan, written = await self._resolve_scope_scenes(
            workspace_id,
            project_id,
            scope_kind=scope_kind,
            scope_id=scope_id,
            start_scene=start_scene,
            end_scene=end_scene,
        )
        total_words = sum(s.words for s in written)
        # Per-scene prompt overhead (~320 words for instructions + rolling mental model) + takeaway call.
        per_scene_prompt = sum(math.ceil((s.words + 320) * TOKENS_PER_WORD) for s in written)
        takeaway_prompt = 600 if written else 0
        prompt_tokens = per_scene_prompt + takeaway_prompt
        completion_tokens = len(written) * SCENE_REACTION_TOKENS + (
            TAKEAWAY_TOKENS if written else 0
        )
        sending = None
        if self._previews is not None:
            from backend.domain.context_parts import MediaLimits

            sending = await self._previews.preview(
                scope,
                workspace_id,
                words=total_words,
                estimated_tokens=prompt_tokens + completion_tokens,
                media=[],
                limits=MediaLimits(),
                role="check",
                project_id=project_id,
            )
        return BetaReaderEstimate(
            scope_kind=scope_kind,
            scope_id=scope_id,
            scenes_total=len(selected_plan),
            written_scenes=len(written),
            words=total_words,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            sending=sending,
        )

    async def start_run(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        scope_kind: BetaScopeKind = "whole",
        scope_id: str | None = None,
        start_scene: int | None = None,
        end_scene: int | None = None,
        lens: BetaLens = BetaLens.GENERAL,
        custom_lens: str = "",
        confirmed_tokens: int | None = None,
        idempotency_key: str = "",
    ) -> tuple[BetaReaderRun, Job]:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        if self._ai is None or self._runner is None:
            raise ValidationError("Beta reader jobs are not configured.")
        cleaned_custom = custom_lens.strip()
        if len(cleaned_custom) > MAX_CUSTOM_LENS_LEN:
            raise ValidationError(
                f"Keep custom reader notes under {MAX_CUSTOM_LENS_LEN} characters."
            )
        branch = await self._journal.working_branch(
            workspace_id=workspace_id, project_id=project_id
        )
        branch_id = None if branch.is_root else branch.id
        fingerprint = request_fingerprint(
            branch_id=branch_id,
            scope_kind=scope_kind,
            scope_id=scope_id,
            start_scene=start_scene,
            end_scene=end_scene,
            lens=lens,
            custom_lens=cleaned_custom,
        )
        if idempotency_key:
            existing = await self._runner.matching_job(
                scope,
                workspace_id,
                project_id,
                idempotency_key,
                kind=BETA_READER_JOB,
                fingerprint=fingerprint,
            )
            if existing:
                original, _ = await self.get_run(
                    scope, workspace_id, project_id, existing.payload["run_id"]
                )
                return original, existing
        est = await self.estimate(
            scope,
            workspace_id,
            project_id,
            scope_kind=scope_kind,
            scope_id=scope_id,
            start_scene=start_scene,
            end_scene=end_scene,
            lens=lens,
            custom_lens=cleaned_custom,
        )
        if est.written_scenes == 0:
            raise ValidationError("No written scenes found in that scope for the beta reader.")
        if est.written_scenes > MAX_BETA_SCENES:
            raise ValidationError(
                f"That scope has {est.written_scenes} written scenes; a beta reader run reads "
                f"at most {MAX_BETA_SCENES}. Choose an arc, beat, or scene range."
            )
        doing = "Running a spoiler-free simulated beta reader"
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
        if self._usage is not None:
            await self._usage.ensure_within_limits(
                workspace_id=workspace_id,
                actor_user_id=scope.actor_user_id,
                estimated_tokens=est.total,
            )

        _, written = await self._resolve_scope_scenes(
            workspace_id,
            project_id,
            scope_kind=scope_kind,
            scope_id=scope_id,
            start_scene=start_scene,
            end_scene=end_scene,
        )

        run_id = f"btr_{uuid7()}"
        now = utcnow()
        run_record = BetaReaderRun(
            workspace_id=workspace_id,
            project_id=project_id,
            id=run_id,
            branch_id=branch_id,
            job_id=None,
            lens=lens,
            custom_lens=cleaned_custom,
            scope_kind=scope_kind,
            scope_id=scope_id,
            status="queued",
            model=self._model,
            scene_count=len(written),
            scenes_completed=0,
            created_by=scope.actor_user_id,
            created_at=now,
            updated_at=now,
        )
        await self._store.save_run(run_record)

        job: Job = await self._runner.submit(
            scope,
            workspace_id,
            project_id,
            JobSubmission(
                kind=BETA_READER_JOB,
                payload={
                    "request_fingerprint": fingerprint,
                    "run_id": run_id,
                    "branch_id": branch_id,
                    "lens": lens.value,
                    "custom_lens": cleaned_custom,
                    "scenes": [
                        {
                            "plan_id": s.plan_id,
                            "scene_number": s.scene_number,
                            "title": s.title,
                            "source_id": s.source_id,
                            "version_id": s.version_id,
                        }
                        for s in written
                    ],
                    "estimated_tokens": est.total,
                },
                idempotency_key=idempotency_key,
            ),
        )
        run_record = replace(run_record, job_id=job.id, updated_at=utcnow())
        await self._store.save_run(run_record)
        return run_record, job

    async def run(self, ctx: JobContext) -> dict[str, Any]:
        """Background job worker: walks scenes strictly in reading order with zero spoilers."""
        payload = ctx.job.payload
        workspace_id = ctx.job.workspace_id
        project_id = ctx.job.project_id
        run_id = str(payload["run_id"])
        branch_id: str | None = payload.get("branch_id")
        lens = BetaLens(payload.get("lens", "general"))
        custom_lens = str(payload.get("custom_lens") or "")
        scene_entries: list[dict[str, Any]] = list(payload.get("scenes") or [])

        run_record = await self._store.get_run(workspace_id, project_id, run_id)
        if run_record is None:
            raise NotFoundError("Beta reader run record was not found.")
        run_record = replace(run_record, status="running", updated_at=utcnow())
        await self._store.save_run(run_record)

        mental_model = ReaderMentalModel()
        predictions_by_scene: list[str] = []
        confusions_all: list[str] = []
        last_model = self._model
        completed_count = 0
        total_steps = max(1, len(scene_entries) + 1)

        try:
            for idx, entry in enumerate(scene_entries, start=1):
                plan_id = str(entry["plan_id"])
                scene_number = int(entry["scene_number"])
                scene_title = str(entry.get("title") or f"Scene {scene_number}")
                source_id = str(entry["source_id"])
                version_id = str(entry["version_id"])

                await ctx.step(
                    f"Reading scene {idx} of {len(scene_entries)}: {scene_title}",
                    int((idx - 1) / total_steps * 100),
                )

                # Load ONLY the raw text of this exact scene version; never canon or plan details.
                _, version, _ = await self._sources.version(
                    workspace_id, project_id, source_id, version_id=version_id
                )
                scene_input = BetaSceneInput.from_raw_prose(
                    scene_number=scene_number,
                    scene_title=scene_title,
                    raw_prose=version.content or "",
                    prior_mental_model=mental_model,
                )
                msgs = beta_reader_scene_messages(
                    scene_input=scene_input,
                    lens=lens,
                    custom_lens=custom_lens,
                )
                est_tokens = (
                    math.ceil(sum(len(m["content"].split()) for m in msgs) * TOKENS_PER_WORD)
                    + SCENE_REACTION_TOKENS
                )
                _, api_key, base_url, sink = await resolve_provider(
                    settings=self._settings,
                    credentials=self._credentials,
                    usage=self._usage,
                    scope=ctx.scope,
                    estimated_tokens=est_tokens,
                    role=ModelRole.CHECK,
                )
                async with ctx.holding():
                    res = await self._ai.generate_structured(
                        messages=msgs,
                        response_format=BetaSceneReaction,
                        model=self._model,
                        api_key=api_key,
                        base_url=base_url,
                    )
                await sink(res.usage, res.model)
                await ctx.used(
                    res.usage.prompt_tokens,
                    res.usage.completion_tokens,
                    res.usage.cached_prompt_tokens,
                )
                last_model = res.model
                reaction: BetaSceneReaction = res.parsed
                mental_model = reaction.updated_mental_model
                completed_count = idx

                note = BetaReaderNote(
                    workspace_id=workspace_id,
                    project_id=project_id,
                    id=f"btn_{uuid7()}",
                    run_id=run_id,
                    plan_id=plan_id,
                    scene_number=scene_number,
                    scene_title=scene_title,
                    source_id=source_id,
                    version_id=version_id,
                    summary_reaction=reaction.summary_reaction,
                    emotional_arc=reaction.emotional_arc,
                    questions_raised=tuple(reaction.questions_raised),
                    predictions=tuple(reaction.predictions),
                    confusion_points=tuple(reaction.confusion_points),
                    highlights=tuple(reaction.highlights),
                    engagement_score=reaction.engagement_score,
                    mental_model_snapshot=mental_model.model_dump(mode="json"),
                )
                await self._store.save_note(note)
                for pred in reaction.predictions:
                    predictions_by_scene.append(f"Scene {scene_number}: {pred}")
                for conf in reaction.confusion_points:
                    confusions_all.append(f"Scene {scene_number}: {conf}")

                run_record = replace(
                    run_record,
                    model=last_model,
                    scenes_completed=completed_count,
                    mental_model=mental_model.model_dump(mode="json"),
                    updated_at=utcnow(),
                )
                await self._store.save_run(run_record)
                ctx.partial = {"run_id": run_id, "scenes_completed": completed_count}

            # Post-run Intent vs. Takeaway comparison (ONLY after all scenes have been read!)
            await ctx.step("Comparing intended reveals with reader takeaway", 90)
            takeaway_dict = await self._compare_takeaway(
                ctx,
                workspace_id=workspace_id,
                project_id=project_id,
                branch_id=branch_id,
                read_plan_ids=[str(e["plan_id"]) for e in scene_entries],
                final_mental_model=mental_model,
                predictions_by_scene=predictions_by_scene,
                confusions_all=confusions_all,
            )

            now = utcnow()
            run_record = replace(
                run_record,
                status="completed",
                model=last_model,
                scenes_completed=completed_count,
                mental_model=mental_model.model_dump(mode="json"),
                takeaway_report=takeaway_dict,
                updated_at=now,
                completed_at=now,
            )
            await self._store.save_run(run_record)
            log_event(
                logger,
                "beta_reader.completed",
                run_id=run_id,
                scenes=completed_count,
                scene_prompt=prompt_version("beta-reader-scene"),
                takeaway_prompt=prompt_version("beta-reader-takeaway"),
            )
            return {"run_id": run_id, "scenes_completed": completed_count}
        except JobCancelled:
            run_record = replace(
                run_record,
                status="cancelled",
                scenes_completed=completed_count,
                mental_model=mental_model.model_dump(mode="json"),
                updated_at=utcnow(),
            )
            await self._store.save_run(run_record)
            raise
        except Exception:
            run_record = replace(
                run_record,
                status="failed",
                scenes_completed=completed_count,
                mental_model=mental_model.model_dump(mode="json"),
                updated_at=utcnow(),
            )
            await self._store.save_run(run_record)
            raise

    async def _compare_takeaway(
        self,
        ctx: JobContext,
        *,
        workspace_id: str,
        project_id: str,
        branch_id: str | None,
        read_plan_ids: list[str],
        final_mental_model: ReaderMentalModel,
        predictions_by_scene: list[str],
        confusions_all: list[str],
    ) -> dict[str, Any]:
        with working_in(branch_id):
            items = await self._reader.list_plan_items(
                workspace_id=workspace_id, project_id=project_id
            )
            facts = await self._reader.list_facts(
                workspace_id=workspace_id, project_id=project_id, limit=500
            )
            beliefs = await self._reader.list_beliefs(
                workspace_id=workspace_id, project_id=project_id, limit=500
            )
            entities = await self._reader.list_entities(
                workspace_id=workspace_id, project_id=project_id, include_retired=True, limit=1000
            )

        entity_names = {e.id: e.name for e in entities}
        fact_by_id = {f.id: f for f in facts}
        all_scenes = reading_order(items)
        journey = reader_journey(all_scenes, facts, beliefs)
        read_set = set(read_plan_ids)

        intended_reveals: list[str] = []
        shown_in_scope: set[str] = set()
        for step in journey:
            if step.scene.id not in read_set:
                continue
            for rev in step.shown:
                fact = fact_by_id.get(rev.fact_id)
                if fact is None:
                    continue
                shown_in_scope.add(fact.id)
                label = _format_fact_label(fact, entity_names)
                tag = "main reveal" if rev.main_reveal else rev.how
                intended_reveals.append(
                    f"Scene {step.number} ({step.scene.title}) [{tag}]: {label}"
                )

        unrevealed_secrets = [
            _format_fact_label(f, entity_names)
            for f in facts
            if f.closed_revision is None
            and f.status is FactStatus.ASSERTED
            and f.visibility is FactVisibility.SECRET
            and f.id not in shown_in_scope
        ][:25]

        msgs = beta_reader_takeaway_messages(
            intended_reveals=intended_reveals,
            unrevealed_secrets=unrevealed_secrets,
            final_mental_model=final_mental_model,
            scene_predictions=predictions_by_scene,
            confusion_points=confusions_all,
        )
        est_tokens = (
            math.ceil(sum(len(m["content"].split()) for m in msgs) * TOKENS_PER_WORD)
            + TAKEAWAY_TOKENS
        )
        _, api_key, base_url, sink = await resolve_provider(
            settings=self._settings,
            credentials=self._credentials,
            usage=self._usage,
            scope=ctx.scope,
            estimated_tokens=est_tokens,
            role=ModelRole.CHECK,
        )
        async with ctx.holding():
            res = await self._ai.generate_structured(
                messages=msgs,
                response_format=BetaTakeawayReport,
                model=self._model,
                api_key=api_key,
                base_url=base_url,
            )
        await sink(res.usage, res.model)
        await ctx.used(
            res.usage.prompt_tokens,
            res.usage.completion_tokens,
            res.usage.cached_prompt_tokens,
        )
        return dict(res.parsed.model_dump(mode="json"))

    async def list_runs(
        self, scope: AccessScope, workspace_id: str, project_id: str, *, limit: int = 30
    ) -> list[BetaReaderRun]:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        branch = await self._journal.working_branch(
            workspace_id=workspace_id, project_id=project_id
        )
        branch_id = None if branch.is_root else branch.id
        return list(
            await self._store.list_runs(workspace_id, project_id, branch_id=branch_id, limit=limit)
        )

    async def get_run(
        self, scope: AccessScope, workspace_id: str, project_id: str, run_id: str
    ) -> tuple[BetaReaderRun, list[BetaReaderNote]]:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        run = await self._store.get_run(workspace_id, project_id, run_id)
        branch = await self._journal.working_branch(
            workspace_id=workspace_id, project_id=project_id
        )
        if run is None or run.branch_id != (None if branch.is_root else branch.id):
            raise NotFoundError("That beta reader run was not found.")
        notes = list(await self._store.list_notes(workspace_id, project_id, run_id))
        return run, notes


__all__ = [
    "BetaReaderEstimate",
    "BetaReaderService",
    "BetaScopeKind",
]
