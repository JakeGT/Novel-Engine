"""The scene studio (ADR-022): a scene's prose, drafts, checks and the work behind them."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Header, Query, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from backend.api.auth import get_project_scope, require_project_scope
from backend.api.dependencies import get_auth_service, get_container, get_settings
from backend.api.v1.assistant_settings import confirmed_tokens
from backend.container import Container
from backend.core.config import Settings
from backend.domain.check_passes import (
    PASS_DESCRIPTIONS,
    PASS_LABELS,
    CheckPass,
    PassEstimate,
)
from backend.domain.dismissals import MAX_NOTE, DismissReason, FindingDismissal
from backend.domain.drafting import DraftFinding, word_count
from backend.domain.errors import DomainError, RateLimitedError
from backend.domain.identity import AccessScope
from backend.domain.jobs import Job
from backend.domain.sources import SourceVersion
from backend.domain.streaming import (
    KEEPALIVE_SECONDS,
    POLL_SECONDS,
    STREAM_SECONDS,
    sse_comment,
    sse_event,
)
from backend.domain.studio import (
    MAX_DIRECTION,
    MAX_VARIANTS,
    MAX_VOICE,
    MAX_WORDS,
    MIN_WORDS,
    AssistantFinding,
    SceneDraft,
)
from backend.domain.usage_controls import CheckProfile
from backend.services.auth_service import AuthService
from backend.services.scene_plan_card import ScenePlanCardService
from backend.services.scene_reading import ReadingStatus, SceneReadingService
from backend.services.studio_service import Checking, Estimate, StudioService, StudioState

router = APIRouter(prefix="/projects/{project_id}", tags=["studio"])


def get_studio(container: Container = Depends(get_container)) -> StudioService:
    return container.studio_service  # type: ignore[no-any-return]


def get_reading(container: Container = Depends(get_container)) -> SceneReadingService:
    return container.scene_reading  # type: ignore[no-any-return]


def get_plan_card(container: Container = Depends(get_container)) -> ScenePlanCardService:
    return container.scene_plan_card  # type: ignore[no-any-return]


async def _answer(
    state: StudioState, reading: SceneReadingService, workspace_id: str, project_id: str
) -> StudioModel:
    status = await reading.status(workspace_id, project_id, state.scene.id)
    return _model(state, status)


class DismissalModel(BaseModel):
    """The author dismissed this finding, and why (CON-010, CON-016)."""

    id: str
    reason: DismissReason
    # The author's own words, when the reason is theirs.
    note: str = ""
    # None: dismissed until the words it points at change.
    expires_at: datetime | None = None
    created_at: datetime
    # A wider dismissal (CON-016): what it applies to, in words, e.g. "Stock phrasing, in
    # every scene from “A” to “B”". None for one of this scene only.
    applies_to: str | None = None
    # The wider dismissal it comes from; undoing it brings the findings back everywhere.
    scope_id: str | None = None


class AboutModel(BaseModel):
    """A character of the scene that a finding names (CON-016)."""

    entity_id: str
    name: str


class CheckModel(BaseModel):
    code: str
    severity: str
    message: str
    start: int | None = None
    end: int | None = None
    # Names this finding when dismissing it; the same finding on the same words keeps it.
    key: str = ""
    dismissal: DismissalModel | None = None
    # Dismissed before, and back because what it says has changed since (CON-016).
    came_back: bool = False
    # The scene's characters it names: it can be dismissed wherever it is about them.
    about: list[AboutModel] | None = None


class NotePictureModel(BaseModel):
    asset_id: str
    version_id: str
    # The picture's name, as the note was made.
    label: str = ""
    # A part the author marked, when the note named one.
    segment_id: str | None = None
    part_label: str | None = None
    # The part as fractions of the picture: left, top, width, height.
    region: list[float] | None = None


class AssistantNoteModel(BaseModel):
    id: str
    category: str
    message: str
    suggestion: str
    start: int | None = None
    end: int | None = None
    key: str = ""
    dismissal: DismissalModel | None = None
    # The pass of the check that found it; None for a note from the earlier all-in-one check.
    check_pass: CheckPass | None = None
    # The scene's characters it names: it can be dismissed wherever it is about them.
    about: list[AboutModel] | None = None
    # A note of the pictures check: the picture it was compared with and the part of it
    # (CON-014), to draw on the picture.
    picture: NotePictureModel | None = None


class DismissRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=64, max_length=64)
    reason: DismissReason
    note: str = Field(default="", max_length=MAX_NOTE)
    # How long it stays dismissed; none means until the words change.
    days: Literal[7, 30] | None = None
    # Where it stays dismissed (CON-016): this scene only (the default); wherever this kind
    # of finding is about one character it names (``entity_id``); or in every scene from
    # ``from_plan_id`` to ``to_plan_id`` in reading order.
    applies: Literal["scene", "character", "range"] = "scene"
    entity_id: str | None = None
    from_plan_id: str | None = None
    to_plan_id: str | None = None


class VersionModel(BaseModel):
    id: str
    number: int
    words: int
    origin: str
    parent_version_id: str | None = None
    draft_id: str | None = None
    manifest_id: str | None = None
    created_at: datetime


class DraftModel(BaseModel):
    id: str
    number: int
    job_id: str
    manifest_id: str | None = None
    model: str
    content: str
    words: int
    created_at: datetime
    draft_mode: Literal["whole", "continue"] = "whole"
    target_beat_ids: list[str] = Field(default_factory=list)
    checks: list[CheckModel]
    assistant: list[AssistantNoteModel]


class JobModel(BaseModel):
    id: str
    kind: str
    status: str
    stage: str
    progress: int
    error_code: str | None = None
    error_message: str | None = None
    cancel_requested: bool
    prompt_tokens: int
    completion_tokens: int
    # Of the prompt tokens, those the provider read back from its cache.
    cached_prompt_tokens: int = 0
    # What the provider reported the job cost, in US dollars; null when it did not say.
    provider_cost_usd: float | None = None
    # True for a check the story's checking profile started after a save or a kept draft.
    automatic: bool = False
    result: dict
    created_at: datetime
    finished_at: datetime | None = None


class ReadingModel(BaseModel):
    """The last time this scene was read into the story, and whether it has changed since."""

    # None when it has never been read.
    version_id: str | None = None
    version_number: int | None = None
    read_at: datetime | None = None
    passages: int = 0
    # The proposals that came of it, waiting in the review queue or already decided.
    proposals: list[str] = []
    discarded: int = 0
    changed_since: bool


class CheckingModel(BaseModel):
    """How much checking runs on its own in this story, and what it has used here."""

    # on_request, balanced or thorough.
    profile: CheckProfile
    # The most automatic checks may use for one scene in a day, and what they used here.
    scene_tokens: int
    spent_tokens: int
    # Thorough: the least time between automatic checks after saving.
    check_minutes: int
    # When a check may next run after a save, if not yet.
    next_after_save: datetime | None = None


class StudioModel(BaseModel):
    scene_id: str
    title: str
    text_id: str | None = None
    version_id: str | None = None
    content: str
    words: int
    versions: list[VersionModel]
    checks: list[CheckModel]
    assistant: list[AssistantNoteModel]
    drafts: list[DraftModel]
    jobs: list[JobModel]
    reading: ReadingModel
    checking: CheckingModel | None = None
    # What saving or keeping just now did about an automatic check: started, busy,
    # too_soon, scene_allowance, needs_confirmation, allowance, no_provider, job_cap or
    # not_started. Null when nothing was due.
    automatic: str | None = None


class SaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(max_length=500_000)
    base_version_id: str | None = None


class DraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    variants: int = Field(default=1, ge=1, le=MAX_VARIANTS)
    words: int = Field(default=800, ge=MIN_WORDS, le=MAX_WORDS)
    direction: str = Field(default="", max_length=MAX_DIRECTION)
    verify_and_repair: bool = False
    beat_plan: bool = False
    mode: Literal["whole", "continue"] = "whole"
    target_beat_ids: list[str] = Field(default_factory=list, max_length=20)
    polish_voices: bool = False


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    draft_id: str | None = None
    # What the assistant checks, one pass each; every pass when left out (CON-008).
    passes: list[CheckPass] | None = Field(default=None, max_length=len(CheckPass))


class KeepRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_version_id: str | None = None


class SentPictureModel(BaseModel):
    asset_id: str
    version_id: str
    name: str


class SendingModel(BaseModel):
    """What a request would send and where, before it is sent (CTX-013). The same
    document is the ``sending`` member of a ``409 needs_confirmation`` problem."""

    provider: str
    provider_label: str
    model: str
    # The host it goes to ("openrouter.ai"); empty for the author's own computer.
    destination: str
    where: Literal["company", "your_computer", "local_network"]
    where_words: str
    words: int
    estimated_tokens: int
    pictures: list[SentPictureModel]
    # How much the model reads at most, when its provider's list or the operator says.
    context_tokens: int | None = None
    fits: bool | None = None
    role: str | None = None
    reasoning_effort: str = "default"


class _EstimateTotals(BaseModel):
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    context_words: int
    sending: SendingModel | None = None


class EstimateModel(_EstimateTotals):
    beat_plan_sending: SendingModel | None = None


class PassEstimateModel(BaseModel):
    """One pass of a check with the assistant: what it looks at and roughly what it uses."""

    check_pass: CheckPass
    label: str
    description: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


class CheckEstimateModel(_EstimateTotals):
    # Each pass asked about, in the order they run.
    passes: list[PassEstimateModel] = Field(default_factory=list)


def pass_estimate(found: PassEstimate) -> PassEstimateModel:
    return PassEstimateModel(
        check_pass=found.check,
        label=PASS_LABELS[found.check],
        description=PASS_DESCRIPTIONS[found.check],
        prompt_tokens=found.prompt_tokens,
        completion_tokens=found.completion_tokens,
        total_tokens=found.total,
    )


def check_estimate_model(found: Estimate) -> CheckEstimateModel:
    return CheckEstimateModel(
        prompt_tokens=found.prompt_tokens,
        completion_tokens=found.completion_tokens,
        total_tokens=found.total,
        context_words=found.context_words,
        passes=[pass_estimate(item) for item in found.passes],
    )


class VoiceModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    notes: str = Field(default="", max_length=MAX_VOICE)


def _dismissal(found: FindingDismissal | None) -> DismissalModel | None:
    if found is None:
        return None
    return DismissalModel(
        id=found.id,
        reason=found.reason,
        note=found.note,
        expires_at=found.expires_at,
        created_at=found.created_at,
        applies_to=found.applies_to or None,
        scope_id=found.scope_id,
    )


def _check(
    finding: DraftFinding, key: str = "", dismissal: FindingDismissal | None = None
) -> CheckModel:
    return CheckModel(
        code=finding.code,
        severity=finding.severity.value,
        message=finding.message,
        start=finding.start,
        end=finding.end,
        key=key,
        dismissal=_dismissal(dismissal),
    )


def _note(
    finding: AssistantFinding, key: str = "", dismissal: FindingDismissal | None = None
) -> AssistantNoteModel:
    return AssistantNoteModel(
        id=finding.id,
        category=finding.category,
        message=finding.message,
        suggestion=finding.suggestion,
        start=finding.start,
        end=finding.end,
        key=key,
        dismissal=_dismissal(dismissal),
        check_pass=_check_pass(finding.check_pass),
        picture=_note_picture(finding),
    )


def _note_picture(finding: AssistantFinding) -> NotePictureModel | None:
    anchor = getattr(finding, "picture_anchor", None)
    if anchor is None:
        return None
    return NotePictureModel(
        asset_id=anchor.asset_id,
        version_id=anchor.version_id,
        label=anchor.label,
        segment_id=anchor.segment_id,
        part_label=anchor.part_label,
        region=list(anchor.region) if anchor.region is not None else None,
    )


def _check_pass(value: str | None) -> CheckPass | None:
    try:
        return CheckPass(value) if value else None
    except ValueError:
        return None


def _checks(findings: list[DraftFinding], keys: list[str], state: StudioState) -> list[CheckModel]:
    return [
        _check(f, key, state.dismissals.get(key)).model_copy(
            update={"came_back": key in state.came_back, "about": _about(state, key)}
        )
        for f, key in zip(findings, keys or [""] * len(findings), strict=False)
    ]


def _notes(
    findings: list[AssistantFinding], keys: list[str], state: StudioState
) -> list[AssistantNoteModel]:
    return [
        _note(f, key, state.dismissals.get(key)).model_copy(update={"about": _about(state, key)})
        for f, key in zip(findings, keys or [""] * len(findings), strict=False)
    ]


def _about(state: StudioState, key: str) -> list[AboutModel] | None:
    found = [
        AboutModel(entity_id=entity_id, name=name) for entity_id, name in state.about.get(key, [])
    ]
    return found or None


def _version(version: SourceVersion) -> VersionModel:
    return VersionModel(
        id=version.id,
        number=version.number,
        words=word_count(version.content),
        origin=version.origin.value,
        parent_version_id=version.parent_version_id,
        draft_id=version.draft_id,
        manifest_id=version.manifest_id,
        created_at=version.created_at,
    )


def _job(job: Job) -> JobModel:
    return JobModel(
        id=job.id,
        kind=job.kind,
        status=job.status.value,
        stage=job.stage,
        progress=job.progress,
        error_code=job.error_code,
        error_message=job.error_message,
        cancel_requested=job.cancel_requested,
        prompt_tokens=job.prompt_tokens,
        completion_tokens=job.completion_tokens,
        cached_prompt_tokens=job.cached_prompt_tokens,
        provider_cost_usd=job.provider_cost_usd,
        automatic=bool(job.payload.get("automatic")),
        result=job.result,
        created_at=job.created_at,
        finished_at=job.finished_at,
    )


def _draft(draft: SceneDraft, state: StudioState) -> DraftModel:
    mode: Literal["whole", "continue"] = "continue" if draft.draft_mode == "continue" else "whole"
    return DraftModel(
        id=draft.id,
        number=draft.number,
        job_id=draft.job_id,
        manifest_id=draft.manifest_id,
        model=draft.model,
        content=draft.content,
        words=word_count(draft.content),
        created_at=draft.created_at,
        draft_mode=mode,
        target_beat_ids=list(draft.target_beat_ids),
        checks=_checks(
            state.draft_checks.get(draft.id, []), state.draft_check_keys.get(draft.id, []), state
        ),
        assistant=_notes(
            state.draft_assistant.get(draft.id, []), state.draft_note_keys.get(draft.id, []), state
        ),
    )


def _reading(status: ReadingStatus) -> ReadingModel:
    last = status.last
    return ReadingModel(
        version_id=last.version_id if last else None,
        version_number=status.version_number,
        read_at=last.created_at if last else None,
        passages=last.passages if last else 0,
        proposals=list(last.proposals) if last else [],
        discarded=last.discarded if last else 0,
        changed_since=status.changed_since,
    )


def _checking(found: Checking | None) -> CheckingModel | None:
    if found is None:
        return None
    return CheckingModel(
        profile=found.settings.check_profile,
        scene_tokens=found.settings.scene_tokens,
        spent_tokens=found.spent_tokens,
        check_minutes=found.settings.check_minutes,
        next_after_save=found.next_after_save,
    )


def _model(state: StudioState, reading: ReadingStatus) -> StudioModel:
    content = state.current.content if state.current is not None else ""
    return StudioModel(
        scene_id=state.scene.id,
        title=state.scene.title,
        text_id=state.text.id if state.text is not None else None,
        version_id=state.current.id if state.current is not None else None,
        content=content,
        words=word_count(content),
        versions=[_version(v) for v in reversed(state.versions)],
        checks=_checks(state.checks, state.check_keys, state),
        assistant=_notes(state.assistant, state.note_keys, state),
        drafts=[_draft(d, state) for d in state.drafts],
        jobs=[_job(j) for j in state.jobs],
        reading=_reading(reading),
        checking=_checking(state.checking),
        automatic=state.automatic,
    )


@router.get("/plan/{plan_id}/studio")
async def studio(
    project_id: str,
    plan_id: str,
    scope: AccessScope = Depends(get_project_scope),
    service: StudioService = Depends(get_studio),
    reading: SceneReadingService = Depends(get_reading),
) -> StudioModel:
    state = await service.state(scope, scope.workspace_id or "", project_id, plan_id)
    return await _answer(state, reading, scope.workspace_id or "", project_id)


@router.put("/plan/{plan_id}/studio/text")
async def save_text(
    project_id: str,
    plan_id: str,
    body: SaveRequest,
    scope: AccessScope = Depends(require_project_scope),
    service: StudioService = Depends(get_studio),
    reading: SceneReadingService = Depends(get_reading),
) -> StudioModel:
    state = await service.save(
        scope,
        scope.workspace_id or "",
        project_id,
        plan_id,
        content=body.content,
        base_version_id=body.base_version_id,
    )
    return await _answer(state, reading, scope.workspace_id or "", project_id)


@router.post("/plan/{plan_id}/studio/dismissals")
async def dismiss_finding(
    project_id: str,
    plan_id: str,
    body: DismissRequest,
    scope: AccessScope = Depends(require_project_scope),
    service: StudioService = Depends(get_studio),
    reading: SceneReadingService = Depends(get_reading),
) -> StudioModel:
    """Dismiss a check or a note on this scene with a reason. The text is not changed."""
    state = await service.dismiss(
        scope,
        scope.workspace_id or "",
        project_id,
        plan_id,
        key=body.key,
        reason=body.reason,
        note=body.note,
        days=body.days,
        applies=body.applies,
        entity_id=body.entity_id,
        from_plan_id=body.from_plan_id,
        to_plan_id=body.to_plan_id,
    )
    return await _answer(state, reading, scope.workspace_id or "", project_id)


@router.delete("/plan/{plan_id}/studio/dismissals/{dismissal_id}")
async def undo_dismissal(
    project_id: str,
    plan_id: str,
    dismissal_id: str,
    scope: AccessScope = Depends(require_project_scope),
    service: StudioService = Depends(get_studio),
    reading: SceneReadingService = Depends(get_reading),
) -> StudioModel:
    """Bring a dismissed finding back."""
    state = await service.undo_dismissal(
        scope, scope.workspace_id or "", project_id, plan_id, dismissal_id
    )
    return await _answer(state, reading, scope.workspace_id or "", project_id)


@router.post("/plan/{plan_id}/studio/estimate")
async def estimate(
    project_id: str,
    plan_id: str,
    body: DraftRequest,
    scope: AccessScope = Depends(get_project_scope),
    service: StudioService = Depends(get_studio),
) -> EstimateModel:
    found = await service.estimate(
        scope,
        scope.workspace_id or "",
        project_id,
        plan_id,
        variants=body.variants,
        words=body.words,
        beat_plan=body.beat_plan,
        mode=body.mode,
        target_beat_ids=body.target_beat_ids,
        polish_voices=body.polish_voices,
        verify_and_repair=body.verify_and_repair,
    )
    return EstimateModel(
        beat_plan_sending=SendingModel(**found.beat_plan_sending.as_dict())
        if found.beat_plan_sending
        else None,
        prompt_tokens=found.prompt_tokens,
        completion_tokens=found.completion_tokens,
        total_tokens=found.total,
        context_words=found.context_words,
        sending=SendingModel(**found.sending.as_dict()) if found.sending is not None else None,
    )


@router.post("/plan/{plan_id}/studio/drafts", status_code=status.HTTP_202_ACCEPTED)
async def start_draft(
    project_id: str,
    plan_id: str,
    body: DraftRequest,
    scope: AccessScope = Depends(require_project_scope),
    service: StudioService = Depends(get_studio),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", max_length=200),
    confirmed: int | None = Depends(confirmed_tokens),
) -> JobModel:
    job = await service.start_draft(
        scope,
        scope.workspace_id or "",
        project_id,
        plan_id,
        variants=body.variants,
        words=body.words,
        direction=body.direction,
        idempotency_key=idempotency_key or "",
        confirmed_tokens=confirmed,
        verify_and_repair=body.verify_and_repair,
        beat_plan=body.beat_plan,
        mode=body.mode,
        target_beat_ids=body.target_beat_ids,
        polish_voices=body.polish_voices,
    )
    return _job(job)


@router.post("/plan/{plan_id}/studio/reviews", status_code=status.HTTP_202_ACCEPTED)
async def start_review(
    project_id: str,
    plan_id: str,
    body: ReviewRequest,
    scope: AccessScope = Depends(require_project_scope),
    service: StudioService = Depends(get_studio),
    confirmed: int | None = Depends(confirmed_tokens),
) -> JobModel:
    job = await service.start_review(
        scope,
        scope.workspace_id or "",
        project_id,
        plan_id,
        draft_id=body.draft_id,
        passes=body.passes,
        confirmed_tokens=confirmed,
    )
    return _job(job)


@router.get("/plan/{plan_id}/studio/check-estimate")
async def check_estimate(
    project_id: str,
    plan_id: str,
    passes: list[CheckPass] | None = Query(default=None, max_length=len(CheckPass)),
    draft_id: str | None = Query(default=None, max_length=200),
    scope: AccessScope = Depends(get_project_scope),
    service: StudioService = Depends(get_studio),
) -> CheckEstimateModel:
    """Roughly what a check with the assistant of this scene's text (or one draft) reads
    and writes, pass by pass, so its cost can be said before choosing. Every pass when
    none are named. Calls no model."""
    found = await service.review_estimate(
        scope, scope.workspace_id or "", project_id, plan_id, draft_id=draft_id, passes=passes
    )
    return check_estimate_model(found)


@router.post("/plan/{plan_id}/studio/readings", status_code=status.HTTP_202_ACCEPTED)
async def start_reading(
    project_id: str,
    plan_id: str,
    scope: AccessScope = Depends(require_project_scope),
    reading: SceneReadingService = Depends(get_reading),
    confirmed: int | None = Depends(confirmed_tokens),
) -> JobModel:
    """Read the scene into proposed changes to the story, for review (Phase 6)."""
    job = await reading.start(
        scope, scope.workspace_id or "", project_id, plan_id, confirmed_tokens=confirmed
    )
    return _job(job)


@router.post("/plan/{plan_id}/studio/plan-card", status_code=status.HTTP_202_ACCEPTED)
async def start_plan_card(
    project_id: str,
    plan_id: str,
    scope: AccessScope = Depends(require_project_scope),
    plan_card: ScenePlanCardService = Depends(get_plan_card),
    confirmed: int | None = Depends(confirmed_tokens),
) -> JobModel:
    """Fill in the scene's plan card from its prose, as a plan change for review (Phase 6)."""
    job = await plan_card.start(
        scope, scope.workspace_id or "", project_id, plan_id, confirmed_tokens=confirmed
    )
    return _job(job)


@router.post("/drafts/{draft_id}/keep")
async def keep_draft(
    project_id: str,
    draft_id: str,
    body: KeepRequest,
    scope: AccessScope = Depends(require_project_scope),
    service: StudioService = Depends(get_studio),
    reading: SceneReadingService = Depends(get_reading),
) -> StudioModel:
    state = await service.keep(
        scope, scope.workspace_id or "", project_id, draft_id, base_version_id=body.base_version_id
    )
    return await _answer(state, reading, scope.workspace_id or "", project_id)


@router.delete("/drafts/{draft_id}", status_code=status.HTTP_204_NO_CONTENT)
async def discard_draft(
    project_id: str,
    draft_id: str,
    scope: AccessScope = Depends(require_project_scope),
    service: StudioService = Depends(get_studio),
) -> None:
    await service.discard(scope, scope.workspace_id or "", project_id, draft_id)


@router.get("/jobs/{job_id}")
async def job(
    project_id: str,
    job_id: str,
    scope: AccessScope = Depends(get_project_scope),
    service: StudioService = Depends(get_studio),
) -> JobModel:
    return _job(await service.job(scope, scope.workspace_id or "", project_id, job_id))


# How many streams may be open at once in one server process: for one person (several
# tabs), and for one piece of work. Each costs a read every few tenths of a second.
MAX_STREAMS_PER_PERSON = 6
MAX_STREAMS_PER_JOB = 3
# How often a long stream checks again that the person may still read the work.
RECHECK_SECONDS = 30.0


class OpenStreams:
    """The streams open in this process, by person and by piece of work. Each is let go
    when its stream ends; one whose stream never started is let go when it would have
    ended anyway, so none is held for ever."""

    def __init__(self) -> None:
        self._open: dict[int, tuple[tuple[str, str], tuple[str, str, str], float]] = {}
        self._next = 0

    def take(self, person: tuple[str, str], job: tuple[str, str, str], now: float) -> int:
        self._open = {key: held for key, held in self._open.items() if held[2] > now}
        if sum(1 for held in self._open.values() if held[0] == person) >= MAX_STREAMS_PER_PERSON:
            raise RateLimitedError(
                "You have too many pages following work as it is written. Close one, "
                "then try again."
            )
        if sum(1 for held in self._open.values() if held[1] == job) >= MAX_STREAMS_PER_JOB:
            raise RateLimitedError(
                "This piece of work is already being followed in too many pages. Close "
                "one, then try again."
            )
        self._next += 1
        self._open[self._next] = (person, job, now + STREAM_SECONDS + 60.0)
        return self._next

    def let_go(self, token: int) -> None:
        self._open.pop(token, None)


open_streams = OpenStreams()


@router.get(
    "/jobs/{job_id}/stream",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
async def job_stream(
    project_id: str,
    job_id: str,
    request: Request,
    scope: AccessScope = Depends(get_project_scope),
    service: StudioService = Depends(get_studio),
    auth: AuthService = Depends(get_auth_service),
    settings: Settings = Depends(get_settings),
) -> StreamingResponse:
    """A draft's words as the model writes them, as server-sent events (SCN-002).

    ``text`` carries a draft's new words and the offset they start at (a draft written
    again from the start, by a job taken over, starts again at 0); ``draft_done`` says a
    draft is stored whole and is now among the drafts waiting; ``job`` carries the stage
    and progress when they change; ``end`` closes the stream when the work has finished,
    and ``again`` when the stream has lasted long enough and should be opened again. Work
    that is not a draft sends only ``job`` and ``end``. Read access is checked before the
    stream opens and again every half minute while it lasts."""
    # Also: ``end`` when the work may no longer be read, ``again`` when the session the
    # stream was opened with has ended (the browser then asks with its current one), and
    # 429 beyond a few open streams for one person or one piece of work.
    workspace_id = scope.workspace_id or ""
    first = await service.stream(scope, workspace_id, project_id, job_id, {})
    token = open_streams.take(
        (workspace_id, scope.actor_user_id),
        (workspace_id, project_id, job_id),
        asyncio.get_running_loop().time(),
    )
    session = request.cookies.get(settings.SESSION_COOKIE_NAME)

    async def still_signed_in() -> bool:
        return await auth.signed_in(session)

    return StreamingResponse(
        _job_events(
            request,
            service,
            scope,
            workspace_id,
            project_id,
            job_id,
            first,
            still_signed_in,
            token,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _job_events(
    request: Request,
    service: StudioService,
    scope: AccessScope,
    workspace_id: str,
    project_id: str,
    job_id: str,
    first: tuple[Job, list],
    still_signed_in: Callable[[], Awaitable[bool]],
    token: int,
) -> AsyncIterator[bytes]:
    try:
        loop = asyncio.get_running_loop()
        started = last_sent = checked = loop.time()
        offsets: dict[int, int] = {}
        stored: set[int] = set()
        seen: tuple | None = None
        job, parts = first
        while True:
            for part in parts:
                if part.text:
                    yield sse_event(
                        "text", {"number": part.number, "offset": part.offset, "text": part.text}
                    )
                    last_sent = loop.time()
                offsets[part.number] = part.offset + len(part.text)
                if part.done and part.number not in stored:
                    stored.add(part.number)
                    yield sse_event("draft_done", {"number": part.number})
            state = (job.status.value, job.stage, job.progress, job.cancel_requested)
            if state != seen:
                seen = state
                yield sse_event(
                    "job",
                    {
                        "status": job.status.value,
                        "stage": job.stage,
                        "progress": job.progress,
                        "cancel_requested": job.cancel_requested,
                    },
                )
                last_sent = loop.time()
            if job.status.finished:
                yield sse_event("end", {"status": job.status.value})
                return
            now = loop.time()
            if now - started >= STREAM_SECONDS:
                yield sse_event("again", {})
                return
            if await request.is_disconnected():
                return
            if now - last_sent >= KEEPALIVE_SECONDS:
                yield sse_comment("still working")
                last_sent = now
            await asyncio.sleep(POLL_SECONDS)
            again = loop.time() - checked >= RECHECK_SECONDS
            if again:
                checked = loop.time()
                if not await still_signed_in():
                    # Signed out (or the session was replaced): nothing more is sent on
                    # this session. Opened again, the stream asks for the current one.
                    yield sse_event("again", {})
                    return
            try:
                job, parts = await service.stream(
                    scope, workspace_id, project_id, job_id, offsets, authorize=again
                )
            except DomainError:
                # No longer allowed to read it (or it is gone): the stream ends plainly.
                yield sse_event("end", {"status": job.status.value, "reason": "unavailable"})
                return
    finally:
        open_streams.let_go(token)


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(
    project_id: str,
    job_id: str,
    scope: AccessScope = Depends(require_project_scope),
    service: StudioService = Depends(get_studio),
) -> JobModel:
    return _job(await service.cancel(scope, scope.workspace_id or "", project_id, job_id))


@router.get("/voice")
async def voice(
    project_id: str,
    scope: AccessScope = Depends(get_project_scope),
    service: StudioService = Depends(get_studio),
) -> VoiceModel:
    return VoiceModel(notes=await service.voice(scope, scope.workspace_id or "", project_id))


@router.put("/voice")
async def set_voice(
    project_id: str,
    body: VoiceModel,
    scope: AccessScope = Depends(require_project_scope),
    service: StudioService = Depends(get_studio),
) -> VoiceModel:
    notes = await service.set_voice(scope, scope.workspace_id or "", project_id, body.notes)
    return VoiceModel(notes=notes)
