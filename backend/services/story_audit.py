"""A deep audit of a part of the story (CON-011).

The author picks a part of the plan (a story, an arc, a beat, or the whole plan) and the
passes to run; the audit runs them over every scene in it that has written text, in the
order a reader meets them. It is one background job: estimated before it starts (the
author is asked first above their threshold), cancellable between calls, and every model
call is checked against the person's limits and recorded once.

Its notes are stored like any check's: against the exact version of each scene it read,
under the audit's job, so they also appear beside that version in the studio. The
checks that need no model (the studio's own checks and the plan's order and reveal
checks) are worked out when the results are read, for free. A stopped or failed audit
keeps what it finished.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from backend.core.logging import log_event
from backend.domain.branching import working_in
from backend.domain.canon.plans import PlanItem, PlanKind
from backend.domain.check_passes import CheckPass, PassEstimate
from backend.domain.drafting import DraftFinding
from backend.domain.errors import NotFoundError, ValidationError
from backend.domain.identity import AccessScope
from backend.domain.jobs import Job
from backend.domain.knowledge import reading_order
from backend.domain.sources import SourceVersion
from backend.domain.studio import AUDIT_JOB, AssistantFinding
from backend.domain.tenancy import Permission
from backend.domain.usage_controls import NeedsConfirmation
from backend.services.job_runner import JobContext, JobSubmission
from backend.services.scene_checks import pass_finished, pass_notes, pass_role
from backend.services.send_preview import (
    agreed_sending,
    ask_again_before_sending,
    ask_before_sending,
    with_preview,
)

logger = logging.getLogger(__name__)

# The most scenes one audit reads: a larger part of the story is audited in parts.
MAX_AUDIT_SCENES = 60
WHOLE_PLAN = ""
# Stands for "the scenes a what-if has written differently" in an audit's ``plan_id``:
# an assistant audit over only those, in the what-if (CON-011).
WHAT_IF_CHANGES = "what-if-changes"
# A scene's estimate is kept this long, so starting an audit just estimated (and estimating
# again as the author changes the passes) does not gather every scene's context again. It
# is also keyed by the story's version and the scene's text, so a change makes a new one.
ESTIMATE_SECONDS = 120.0
MAX_KEPT_ESTIMATES = 2_000


@dataclass(frozen=True)
class AuditScene:
    """One scene in the part of the story being audited."""

    scene: PlanItem
    source_id: str | None = None
    version: SourceVersion | None = None
    estimates: tuple[PassEstimate, ...] = ()
    # The pictures its pictures pass may send, as context parts (CTX-013).
    pictures: tuple[Any, ...] = ()

    @property
    def written(self) -> bool:
        return self.version is not None

    @property
    def tokens(self) -> int:
        return sum(item.total for item in self.estimates)


@dataclass(frozen=True)
class AuditEstimate:
    item: PlanItem | None
    passes: tuple[CheckPass, ...]
    scenes: tuple[AuditScene, ...]

    @property
    def written(self) -> list[AuditScene]:
        return [scene for scene in self.scenes if scene.written]

    def pass_totals(self) -> dict[CheckPass, int]:
        totals = dict.fromkeys(self.passes, 0)
        for scene in self.scenes:
            for item in scene.estimates:
                totals[item.check] = totals.get(item.check, 0) + item.total
        return totals

    @property
    def total(self) -> int:
        return sum(scene.tokens for scene in self.scenes)

    @property
    def pictures(self) -> tuple[Any, ...]:
        """Every picture the audit may send, each once."""
        seen: dict[str, Any] = {}
        for scene in self.scenes:
            for part in scene.pictures:
                seen.setdefault(part.key, part)
        return tuple(seen.values())

    @property
    def words(self) -> int:
        return sum(len(scene.version.content.split()) for scene in self.written if scene.version)


@dataclass
class AuditSceneReport:
    plan_id: str
    title: str
    in_plan: bool
    source_id: str | None
    version_id: str
    version_number: int | None
    # Whether the version read is still the scene's newest in this line of the story.
    current: bool
    # checked, partial (stopped or failed part of the way through it: ``passes_done`` says
    # which passes finished), gone (removed from the plan meanwhile), not_checked (stopped
    # or failed first), or waiting (still running).
    status: str
    passes_done: tuple[CheckPass, ...] = ()
    checks: list[DraftFinding] = field(default_factory=list)
    story_checks: list[str] = field(default_factory=list)
    notes: list[AssistantFinding] = field(default_factory=list)
    content: str = ""


@dataclass
class AuditDrift:
    """Voice and relationships across the scenes an audit read (CON-011, CON-018)."""

    job: Job
    voice: Any
    relationships: list[Any]


@dataclass
class AuditReport:
    job: Job
    item: PlanItem | None
    passes: tuple[CheckPass, ...]
    scenes: list[AuditSceneReport]
    # Scenes in that part of the plan with nothing written when the audit started.
    unwritten: list[PlanItem] = field(default_factory=list)


def _passes(values: Any) -> tuple[CheckPass, ...]:
    from backend.services.studio_service import _passes as choose

    return choose(values)


class StoryAudit:
    """Deep audits, built on the studio's checks (``StudioService``)."""

    def __init__(self, studio: Any) -> None:
        self._studio = studio
        # The author's voice across the book (CON-018); set by the container.
        self.voice: Any = None
        # (story, version of it, scene, text version, passes) -> (kept until, estimates,
        # the pictures it may send).
        self._estimates: dict[
            tuple[Any, ...], tuple[float, tuple[PassEstimate, ...], tuple[Any, ...]]
        ] = {}

    def register_jobs(self, runner: Any) -> None:
        runner.register(AUDIT_JOB, self.run, keeps_partial=True)

    # ------------------------------------------------------------------ scope

    async def _part(
        self, scope: AccessScope, workspace_id: str, project_id: str, plan_id: str
    ) -> tuple[PlanItem | None, list[PlanItem]]:
        """The part of the plan asked about and its scenes, in reading order."""
        studio = self._studio
        item: PlanItem | None = None
        if plan_id != WHOLE_PLAN:
            item = await studio._plan.get(scope, workspace_id, project_id, plan_id)
            if not item.is_active:
                raise ValidationError(
                    "That part of the plan was taken out of it, so there is nothing to audit."
                )
            if item.kind is PlanKind.THREAD:
                raise ValidationError(
                    "A thread runs across the plan: audit the parts of the story it runs through."
                )
        items = await studio._reader.list_plan_items(
            workspace_id=workspace_id, project_id=project_id
        )
        order = reading_order(items)
        if item is None:
            return None, order
        if item.kind is PlanKind.SCENE:
            return item, [item]
        parents = {entry.id: entry.parent_id for entry in items}

        def under(scene: PlanItem) -> bool:
            seen: set[str] = set()
            parent = scene.parent_id
            while parent and parent not in seen:
                if parent == item.id:
                    return True
                seen.add(parent)
                parent = parents.get(parent)
            return False

        return item, [scene for scene in order if under(scene)]

    async def estimate(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        plan_id: str,
        passes: Any = None,
    ) -> AuditEstimate:
        """What auditing this part of the story would read, scene by scene and pass by pass.
        Calls no model."""
        studio = self._studio
        await studio._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        chosen = _passes(passes)
        item, scenes = await self._part(scope, workspace_id, project_id, plan_id)
        return await self._estimate_scenes(scope, workspace_id, project_id, item, scenes, chosen)

    async def estimate_changed(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        what_if_id: str,
        passes: Any = None,
    ) -> tuple[AuditEstimate, str]:
        """What auditing only the scenes a what-if has written differently from the main
        story would read and use, in the what-if, scene by scene. Calls no model. Returns
        the estimate and the what-if's id (an audit is started in it)."""
        studio = self._studio
        await studio._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        branch = await studio._journal.get_branch(
            workspace_id=workspace_id, project_id=project_id, branch_id=what_if_id
        )
        if branch is None or branch.is_root:
            raise NotFoundError("That what-if was not found.")
        chosen = _passes(passes)
        main_links = dict(
            await studio._store.manuscripts_for(
                workspace_id=workspace_id,
                project_id=project_id,
                branch_id=await self._root_id(workspace_id, project_id),
            )
        )
        with working_in(branch.id):
            links = dict(
                await studio._store.manuscripts_for(
                    workspace_id=workspace_id, project_id=project_id, branch_id=branch.id
                )
            )
            items = await studio._reader.list_plan_items(
                workspace_id=workspace_id, project_id=project_id
            )
            pairs: list[tuple[PlanItem, str | None, str]] = []
            for scene in reading_order(items):
                mine = links.get(scene.id)
                if mine is None:
                    continue
                theirs = main_links.get(scene.id)
                if theirs != mine:
                    pairs.append((scene, theirs, mine))
            changed = await self._written_differently(workspace_id, project_id, pairs)
            found = await self._estimate_scenes(
                scope, workspace_id, project_id, None, changed, chosen
            )
        return found, branch.id

    async def _root_id(self, workspace_id: str, project_id: str) -> str:
        with working_in(None):
            root = await self._studio._journal.working_branch(
                workspace_id=workspace_id, project_id=project_id
            )
        return str(root.id)

    async def _written_differently(
        self,
        workspace_id: str,
        project_id: str,
        pairs: Sequence[tuple[PlanItem, str | None, str]],
    ) -> list[PlanItem]:
        """The scenes whose what-if text says anything other than the main story's, from
        (scene, main text, what-if text). The texts' stored checksums are compared, read
        in one query, so no scene's words are loaded; a scene with no main text, or a
        store that cannot list checksums, is read text by text."""
        store = getattr(self._studio._sources, "_store", None)
        latest = getattr(store, "latest_hashes", None)
        hashes: dict[str, str] | None = None
        if latest is not None and pairs:
            ids = sorted({mine for _, _, mine in pairs} | {t for _, t, _ in pairs if t})
            hashes = await latest(workspace_id=workspace_id, project_id=project_id, source_ids=ids)
        changed: list[PlanItem] = []
        for scene, theirs, mine in pairs:
            if hashes is None or not theirs:
                differs = await self._differs(workspace_id, project_id, theirs, mine)
            elif mine not in hashes:
                differs = False  # the what-if's text is gone: nothing written to audit
            else:
                differs = hashes.get(theirs) != hashes[mine]
            if differs:
                changed.append(scene)
        return changed

    async def _differs(
        self, workspace_id: str, project_id: str, main: str | None, what_if: str
    ) -> bool:
        """Whether a what-if's text for a scene says anything other than the main story's."""
        sources = self._studio._sources
        try:
            _, ours, _ = await sources.version(workspace_id, project_id, what_if)
        except NotFoundError:
            return False
        if not main:
            return bool(ours.content.strip())
        try:
            _, theirs, _ = await sources.version(workspace_id, project_id, main)
        except NotFoundError:
            return True
        return bool(ours.content != theirs.content)

    async def start_changed(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        what_if_id: str,
        *,
        passes: Any = None,
        confirmed_tokens: int | None = None,
        idempotency_key: str = "",
    ) -> Job:
        """Audit only the scenes a what-if has written differently, in the what-if, with the
        passes chosen: estimated, confirmed and limited like any audit."""
        await self._studio._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        found, branch_id = await self.estimate_changed(
            scope, workspace_id, project_id, what_if_id, passes
        )
        if not found.passes:
            raise ValidationError(
                "Choose at least one check for the assistant: the checks without it are "
                "already shown on this page."
            )
        if not found.written:
            raise ValidationError(
                "No scene is written differently in this what-if, so there is nothing to audit."
            )
        with working_in(branch_id):
            return await self.start(
                scope,
                workspace_id,
                project_id,
                WHAT_IF_CHANGES,
                passes=list(found.passes),
                confirmed_tokens=confirmed_tokens,
                idempotency_key=idempotency_key,
                found=found,
            )

    async def _estimate_scenes(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        item: PlanItem | None,
        scenes: list[PlanItem],
        chosen: tuple[CheckPass, ...],
    ) -> AuditEstimate:
        studio = self._studio
        branch = await studio._journal.working_branch(
            workspace_id=workspace_id, project_id=project_id
        )
        story = (workspace_id, project_id, branch.id, branch.head_revision)
        found: list[AuditScene] = []
        for scene in scenes:
            text = await studio._text(workspace_id, project_id, scene.id)
            if text is None:
                found.append(AuditScene(scene))
                continue
            _, current, _ = await studio._sources.version(workspace_id, project_id, text.id)
            estimates: tuple[PassEstimate, ...] = ()
            pictures: tuple[Any, ...] = ()
            if chosen and len([entry for entry in found if entry.written]) < MAX_AUDIT_SCENES:
                estimates, pictures = await self._scene_estimates(
                    scope, story, scene.id, current, chosen
                )
            found.append(AuditScene(scene, text.id, current, estimates, pictures))
        return AuditEstimate(item=item, passes=chosen, scenes=tuple(found))

    async def _scene_estimates(
        self,
        scope: AccessScope,
        story: tuple[str, str, str, int],
        scene_id: str,
        version: SourceVersion,
        chosen: tuple[CheckPass, ...],
    ) -> tuple[tuple[PassEstimate, ...], tuple[Any, ...]]:
        """One scene's estimate, pass by pass, and the pictures it may send: worked out
        once, then kept a short while."""
        key = (*story, scene_id, version.id, chosen)
        now = time.monotonic()
        kept = self._estimates.get(key)
        if kept is not None and kept[0] > now:
            return kept[1], kept[2]
        workspace_id, project_id = story[0], story[1]
        plan = await self._studio.check_plan(
            scope, workspace_id, project_id, scene_id, version.content, chosen
        )
        if len(self._estimates) >= MAX_KEPT_ESTIMATES:
            self._estimates = {k: v for k, v in self._estimates.items() if v[0] > now}
            if len(self._estimates) >= MAX_KEPT_ESTIMATES:
                self._estimates.clear()
        pictures = tuple(part for material in plan.materials for part in material.pictures)
        self._estimates[key] = (now + ESTIMATE_SECONDS, plan.estimates, pictures)
        return plan.estimates, pictures

    # ------------------------------------------------------------------ start

    async def start(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        plan_id: str,
        *,
        passes: Any = None,
        confirmed_tokens: int | None = None,
        idempotency_key: str = "",
        schedule_id: str | None = None,
        found: AuditEstimate | None = None,
    ) -> Job:
        studio = self._studio
        await studio._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        existing = await studio._jobs.find_by_key(
            workspace_id=workspace_id,
            project_id=project_id,
            actor_user_id=scope.actor_user_id,
            idempotency_key=idempotency_key,
        )
        if existing is not None:
            return existing  # type: ignore[no-any-return]
        if found is None:
            found = await self.estimate(scope, workspace_id, project_id, plan_id, passes)
        written = found.written
        if not written:
            raise ValidationError(
                "Nothing in this part of the story is written yet, so there is nothing to audit."
            )
        if len(written) > MAX_AUDIT_SCENES:
            raise ValidationError(
                f"This part of the story has {len(written)} written scenes; an audit reads at "
                f"most {MAX_AUDIT_SCENES}. Audit a smaller part of it."
            )
        total = found.total
        # What the author agreed to send, once asked (absent when nothing asked).
        agreed: dict[str, Any] = {}
        if found.passes:
            from backend.services.studio_service import Estimate

            doing = "Auditing this part of the story"
            # What would be sent and where (CTX-013): pictures going to a company's
            # servers are asked about first, whatever the size.
            sending = await studio.sending(
                scope,
                workspace_id,
                Estimate(
                    prompt_tokens=total,
                    completion_tokens=0,
                    context_words=found.words,
                    pictures=found.pictures,
                ),
                role="check",
            )
            try:
                await studio.confirm(
                    workspace_id,
                    project_id,
                    estimated_tokens=total,
                    confirmed_tokens=confirmed_tokens,
                    doing=doing,
                )
            except NeedsConfirmation as asked:
                raise with_preview(asked, sending) from None
            ask_before_sending(
                sending,
                estimated_tokens=total,
                confirmed_tokens=confirmed_tokens,
                threshold=None,
                doing=doing,
            )
            agreed = {"confirmed_sending": agreed_sending(sending)}
            if studio._usage is not None:
                await studio._usage.ensure_within_limits(
                    workspace_id=workspace_id,
                    actor_user_id=scope.actor_user_id,
                    estimated_tokens=total,
                )
        return await studio._runner.submit(  # type: ignore[no-any-return]
            scope,
            workspace_id,
            project_id,
            JobSubmission(
                kind=AUDIT_JOB,
                payload={
                    "plan_id": plan_id,
                    "branch_id": await studio._draft_branch(workspace_id, project_id),
                    "passes": [item.value for item in found.passes],
                    # The exact versions read: an edit after starting is not audited.
                    "scenes": [
                        {
                            "plan_id": entry.scene.id,
                            "source_id": entry.source_id,
                            "version_id": entry.version.id if entry.version else None,
                        }
                        for entry in written
                    ],
                    "unwritten": [entry.scene.id for entry in found.scenes if not entry.written],
                    "estimated_tokens": total,
                    # What the author confirmed (None when no confirming was needed), and
                    # each scene's part of the estimate: a scene is planned again as it is
                    # read, and the audit stops if it would need more than confirmed.
                    "confirmed_tokens": confirmed_tokens,
                    "scene_tokens": {entry.scene.id: entry.tokens for entry in written},
                    # The route and pictures agreed to (CTX-013): a scene that would send
                    # others, or send them elsewhere, stops the audit as it is read.
                    **agreed,
                    # Started by a schedule the author set up (CON-011), not by a request.
                    **({"schedule_id": schedule_id} if schedule_id else {}),
                },
                idempotency_key=idempotency_key,
            ),
        )

    # -------------------------------------------------------------------- run

    async def run(self, ctx: JobContext) -> dict:
        studio = self._studio
        job = ctx.job
        scope = ctx.scope
        workspace_id, project_id = job.workspace_id, job.project_id
        payload = job.payload
        chosen = _passes(payload.get("passes") or [])
        scenes = list(payload.get("scenes") or [])
        # Each scene as it is finished, and the one under way once a pass of it is done
        # ("partial", with the passes finished): kept if the audit stops part of the way.
        done: list[dict[str, Any]] = []
        ctx.partial = {"scenes": done}
        # An audit taken over from a worker that stopped, or put back when the app was
        # stopping, starts again from the top: a pass an earlier run of it finished is not
        # asked for again, and one sent in groups goes on from the first group it did not
        # finish, so no note is stored twice and no group is left out.
        earlier: list[AssistantFinding] = []
        if chosen:
            earlier = list(
                await studio._store.findings_for_job(
                    workspace_id=workspace_id, project_id=project_id, job_id=job.id
                )
            )
        if studio.runs is not None:
            # Kept as a run (CON-001): the exact versions it reads; once per job.
            try:
                await studio.runs.record_audit(job)
            except Exception as error:  # noqa: BLE001 - the record is extra to the audit
                log_event(logger, "checks.run_not_recorded", error_type=type(error).__name__)
        provider = None
        current_role = None
        total = len(scenes)
        runner = studio.pass_runner()
        # The whole audit's estimate, brought up to date as each scene is planned again.
        expected = int(payload.get("estimated_tokens") or 0)
        planned: dict[str, int] = {
            str(key): int(value) for key, value in (payload.get("scene_tokens") or {}).items()
        }
        for index, entry in enumerate(scenes):
            prefix = f"Scene {index + 1} of {total}: "
            lo = 5 + int(90 * index / max(total, 1))
            hi = 5 + int(90 * (index + 1) / max(total, 1))
            await ctx.step(f"{prefix}reading", lo)
            try:
                _, version, _ = await studio._sources.version(
                    workspace_id, project_id, entry["source_id"], entry["version_id"]
                )
            except NotFoundError:
                done.append({**entry, "status": "gone", "findings": 0, "dropped": 0})
                expected -= planned.pop(entry["plan_id"], 0)
                continue
            scene = await studio._reader.get_plan_item(
                workspace_id=workspace_id, project_id=project_id, plan_id=entry["plan_id"]
            )
            if scene is None or not scene.is_active:
                # Removed from the plan since the audit started: nothing to check it against.
                done.append({**entry, "status": "gone", "findings": 0, "dropped": 0})
                expected -= planned.pop(entry["plan_id"], 0)
                continue
            record: dict[str, Any] = {
                **entry,
                "status": "partial",
                "findings": 0,
                "dropped": 0,
                "passes": {},
            }
            if chosen:
                try:
                    plan = await studio.check_plan(
                        scope, workspace_id, project_id, entry["plan_id"], version.content, chosen
                    )
                except NotFoundError:
                    # Removed from the plan since the audit started: nothing to check it against.
                    done.append({**entry, "status": "gone", "findings": 0, "dropped": 0})
                    expected -= planned.pop(entry["plan_id"], 0)
                    continue
                now = sum(item.total for item in plan.estimates)
                expected += now - planned.get(entry["plan_id"], now)
                planned[entry["plan_id"]] = now
                await studio.confirm_again(
                    workspace_id,
                    project_id,
                    payload,
                    estimated_tokens=expected,
                    doing="Auditing this part of the story",
                )
                if "confirmed_sending" in payload:
                    ask_again_before_sending(
                        payload,
                        await studio.sending(scope, workspace_id, plan.estimate(), role="check"),
                        doing="Auditing this part of the story",
                    )

                def call_key(check: CheckPass, number: int = index) -> str:
                    return f"{job.id}:{job.attempts}:{number}:{check.value}"

                count = len(plan.materials)
                for number, (material, estimate) in enumerate(
                    zip(plan.materials, plan.estimates, strict=True)
                ):
                    check = material.check
                    mine = pass_notes(earlier, check, version.id)
                    if pass_finished(mine, (plan.groups or {}).get(check)):
                        # Finished by an earlier run of this audit: its notes are kept.
                        outcome = {"findings": len(mine), "dropped": 0}
                    else:
                        role = pass_role(check)
                        first = provider is None or current_role != role
                        if first:
                            amount = (
                                int(payload.get("estimated_tokens") or 0)
                                if provider is None
                                else estimate.total
                            )
                            current_role = role
                            provider = await studio._provider(
                                scope,
                                estimated_tokens=amount,
                                role=role,
                                idempotency_key=call_key(check),
                            )
                        result = await runner.run(
                            ctx,
                            materials=(material,),
                            content=version.content,
                            pov=plan.point_of_view,
                            target_kind="version",
                            target_id=version.id,
                            provider=provider,
                            call_key=call_key,
                            # Each call is checked for what it needs: the audit goes as far
                            # as the allowance lets it, and keeps what it finished.
                            remaining_tokens=lambda _number, found=estimate: found.total,
                            progress=(
                                lo + int((hi - lo) * number / max(count, 1)),
                                lo + int((hi - lo) * (number + 1) / max(count, 1)),
                            ),
                            stage=prefix,
                            first_call_checked=first,
                            # A long scene's continuity is sent in groups (CON-013).
                            groups=plan.groups,
                            earlier=mine,
                        )
                        outcome = result.result()["passes"][check.value]
                    record["passes"][check.value] = outcome
                    record["findings"] += int(outcome["findings"])
                    record["dropped"] += int(outcome["dropped"])
                    if not any(item is record for item in done):
                        done.append(record)
            record["status"] = "checked"
            if not any(item is record for item in done):
                done.append(record)
        await ctx.step("Finishing", 98)
        log_event(
            logger,
            "audit.finished",
            scenes=len(done),
            passes=len(chosen),
            kept=sum(int(item.get("findings", 0)) for item in done),
        )
        return {"scenes": done}

    # ------------------------------------------------------------------ drift

    async def drift(
        self, scope: AccessScope, workspace_id: str, project_id: str, job_id: str
    ) -> AuditDrift:
        """Voice and relationships across the exact versions an audit read, in reading
        order, worked out now and for free: the voice against the author's usual, with
        how it moves from the first scenes to the last, and how each pair of characters
        drifts (``backend.domain.drift``)."""
        studio = self._studio
        await studio._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        job = await studio._jobs.get(
            workspace_id=workspace_id, project_id=project_id, job_id=job_id
        )
        if job is None or job.kind != AUDIT_JOB:
            raise NotFoundError("That audit was not found.")
        entries = [dict(entry) for entry in job.payload.get("scenes") or []]
        if self.voice is None:
            raise NotFoundError("Voice is not measured here.")
        # Read in the line of the story the audit read, whichever one is open now.
        with working_in(job.payload.get("branch_id")):
            voice = await self.voice.for_versions(workspace_id, project_id, entries)
            relationships = await self._relationships(workspace_id, project_id, entries)
        return AuditDrift(job=job, voice=voice, relationships=relationships)

    async def _relationships(
        self, workspace_id: str, project_id: str, entries: list[dict[str, Any]]
    ) -> list[Any]:
        from backend.domain.canon.phrasing import phrase
        from backend.domain.drift import PairFact, RangeScene, relationship_drift
        from backend.domain.sources import find_mentions
        from backend.services.plan_service import fact_standing_in
        from backend.services.story_time_service import read_story

        studio = self._studio
        story = await read_story(studio._reader, workspace_id, project_id)
        characters = {
            entity.id: entity.name
            for entity in story.entities.values()
            if entity.type == "Character" and entity.is_active
        }
        facts = []
        for fact in story.facts:
            other = getattr(fact.proposition.object, "entity_id", None)
            subject = fact.proposition.subject_id
            if fact.closed_revision is not None or other is None:
                continue
            if subject in characters and other in characters:
                facts.append(
                    PairFact(
                        fact.id,
                        (subject, other),
                        f"{characters[subject]} {phrase(fact.proposition.predicate)} "
                        f"{characters[other]}",
                    )
                )
        scenes: list[RangeScene] = []
        items: list[PlanItem] = []
        for entry in entries:
            scene = await studio._reader.get_plan_item(
                workspace_id=workspace_id, project_id=project_id, plan_id=str(entry.get("plan_id"))
            )
            if scene is None or not scene.is_active:
                continue
            present = {
                ref.entity_id
                for ref in scene.refs
                if ref.role in ("point_of_view", "participant") and ref.entity_id in characters
            }
            try:
                _, version, _ = await studio._sources.version(
                    workspace_id, project_id, entry.get("source_id") or "", entry.get("version_id")
                )
                names, _, _ = await studio._sources.index_for(
                    workspace_id, project_id, version.source_id, scene_id=scene.id
                )
                for mention in find_mentions(version.content, names):
                    present.update(i for i in mention.entity_ids if i in characters)
            except NotFoundError:
                pass
            scenes.append(RangeScene(scene.id, scene.title, frozenset(present)))
            items.append(scene)
        standing_of = fact_standing_in(story)
        return relationship_drift(
            scenes, facts, characters, lambda fact_id, index: standing_of(fact_id, items[index])
        )

    # ----------------------------------------------------------------- results

    async def recent(
        self, scope: AccessScope, workspace_id: str, project_id: str, plan_id: str
    ) -> list[Job]:
        studio = self._studio
        await studio._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        return await studio._jobs.recent(  # type: ignore[no-any-return]
            workspace_id=workspace_id,
            project_id=project_id,
            kind=AUDIT_JOB,
            plan_id=plan_id,
            limit=5,
            branch_id=await studio._draft_branch(workspace_id, project_id),
        )

    async def report(
        self, scope: AccessScope, workspace_id: str, project_id: str, job_id: str
    ) -> AuditReport:
        """An audit's results, scene by scene: the notes it found in the version it read,
        and the checks that need no model, worked out now for that version."""
        studio = self._studio
        await studio._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        job = await studio._jobs.get(
            workspace_id=workspace_id, project_id=project_id, job_id=job_id
        )
        if job is None or job.kind != AUDIT_JOB:
            raise NotFoundError("That audit was not found.")
        if job.payload.get("plan_id") == WHAT_IF_CHANGES:
            # Only a what-if's own scenes: read in that what-if, whichever line is open now.
            with working_in(job.payload.get("branch_id")):
                return await self._report_of(scope, job)
        return await self._report_of(scope, job)

    async def _report_of(self, scope: AccessScope, job: Job) -> AuditReport:
        studio = self._studio
        workspace_id, project_id = job.workspace_id, job.project_id
        payload = job.payload
        plan_id = str(payload.get("plan_id") or WHOLE_PLAN)
        item: PlanItem | None = None
        items = await studio._reader.list_plan_items(
            workspace_id=workspace_id, project_id=project_id
        )
        by_id = {entry.id: entry for entry in items if entry.is_active}
        if plan_id not in (WHOLE_PLAN, WHAT_IF_CHANGES):
            item = by_id.get(plan_id)
        notes = await studio._store.findings_for_job(
            workspace_id=workspace_id, project_id=project_id, job_id=job.id
        )
        recorded = {
            str(entry.get("plan_id")): entry for entry in (job.result or {}).get("scenes", [])
        }
        finished = {plan: str(entry.get("status") or "checked") for plan, entry in recorded.items()}
        story_checks: dict[str, list[str]] = {}
        try:
            reading = await studio._plan.outline(scope, workspace_id, project_id)
            for found in reading.open:
                if found.kind == "problem":
                    story_checks.setdefault(found.plan_id, []).append(found.message)
        except Exception as error:  # noqa: BLE001 - the plan's own checks are extra here
            log_event(logger, "audit.story_checks_skipped", error_type=type(error).__name__)
        report_passes = _passes(payload.get("passes") or [])
        scenes: list[AuditSceneReport] = []
        for entry in payload.get("scenes") or []:
            scene_id = str(entry.get("plan_id"))
            scene = by_id.get(scene_id)
            version_id = str(entry.get("version_id"))
            report = AuditSceneReport(
                plan_id=scene_id,
                title=scene.title if scene else "A scene no longer in the plan",
                in_plan=scene is not None,
                source_id=entry.get("source_id"),
                version_id=version_id,
                version_number=None,
                current=False,
                status=finished.get(scene_id)
                or ("waiting" if not job.status.finished else "not_checked"),
                story_checks=story_checks.get(scene_id, []),
                notes=[note for note in notes if note.target_id == version_id],
            )
            if report.status == "partial":
                ran = (recorded[scene_id].get("passes") or {}).keys()
                report.passes_done = tuple(check for check in report_passes if check.value in ran)
            try:
                _, version, _ = await studio._sources.version(
                    workspace_id, project_id, entry.get("source_id") or "", version_id
                )
            except NotFoundError:
                scenes.append(report)
                continue
            report.version_number = version.number
            report.content = version.content
            if scene is not None:
                text = await studio._text(workspace_id, project_id, scene.id)
                if text is not None:
                    _, current, _ = await studio._sources.version(workspace_id, project_id, text.id)
                    report.current = current.id == version.id
                brief = await studio.brief(workspace_id, project_id, scene)
                report.checks = await studio._check(
                    workspace_id,
                    project_id,
                    report.source_id,
                    version.content,
                    brief,
                    scene_id=scene.id,
                )
            scenes.append(report)
        unwritten = [by_id[pid] for pid in payload.get("unwritten") or [] if pid in by_id]
        return AuditReport(
            job=job,
            item=item,
            passes=report_passes,
            scenes=scenes,
            unwritten=unwritten,
        )


__all__ = [
    "AuditDrift",
    "MAX_AUDIT_SCENES",
    "WHAT_IF_CHANGES",
    "WHOLE_PLAN",
    "AuditEstimate",
    "AuditReport",
    "AuditScene",
    "AuditSceneReport",
    "StoryAudit",
]
