"""HTTP endpoints for character voice profiles, samples, harvesting, auditions, beat sheets, and voice polish (ADR-031)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from backend.api.auth import get_project_scope, require_project_scope
from backend.api.dependencies import get_container
from backend.api.v1.assistant_settings import confirmed_tokens
from backend.api.v1.studio import EstimateModel, SendingModel
from backend.container import Container
from backend.domain.character_voice import (
    COMMON_REGISTERS,
    MAX_BEAT_TEXT_CHARS,
    MAX_BEATS_PER_SCENE,
    MAX_NOTES_CHARS,
    MAX_REGISTER_TAG_CHARS,
    MAX_RULE_CHARS,
    MAX_SAMPLE_LINE_CHARS,
    MAX_SAMPLE_NOTE_CHARS,
    BeatStatus,
    CharacterVoiceProfile,
    CharacterVoiceSample,
    SampleOrigin,
    SampleStatus,
    SceneBeat,
    SceneBeatSheet,
    SpeechRules,
)
from backend.domain.identity import AccessScope
from backend.services.beat_sheet_service import BeatSheetService
from backend.services.character_voice_service import (
    MAX_AUDITION_SITUATION_CHARS,
    CharacterVoiceService,
    HarvestedLine,
    SimpleEstimate,
)

router = APIRouter(prefix="/projects/{project_id}", tags=["character-voices"])


def get_voice_service(container: Container = Depends(get_container)) -> CharacterVoiceService:
    return container.character_voice_service  # type: ignore[no-any-return]


def get_beat_service(container: Container = Depends(get_container)) -> BeatSheetService:
    return container.beat_sheet_service  # type: ignore[no-any-return]


# ------------------------------------------------------------ DTOs


class SpeechRulesModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cadence: str = Field(default="", max_length=MAX_RULE_CHARS)
    vocabulary: str = Field(default="", max_length=MAX_RULE_CHARS)
    contractions: str = Field(default="", max_length=MAX_RULE_CHARS)
    verbal_tics: str = Field(default="", max_length=MAX_RULE_CHARS)
    never_does: str = Field(default="", max_length=MAX_RULE_CHARS)
    notes: str = Field(default="", max_length=MAX_NOTES_CHARS)


class VoiceProfileModel(BaseModel):
    id: str
    entity_id: str
    branch_id: str | None = None
    applies_from: float | None = None
    applies_until: float | None = None
    speech_rules: SpeechRulesModel
    updated_at: datetime


class VoiceSampleModel(BaseModel):
    id: str
    entity_id: str
    branch_id: str | None = None
    line: str
    register_tag: str = ""
    partner_entity_id: str | None = None
    note: str = ""
    origin: SampleOrigin
    status: SampleStatus
    pinned: bool = False
    source_text_id: str | None = None
    version_id: str | None = None
    created_at: datetime


class VoiceBundleModel(BaseModel):
    entity_id: str
    entity_name: str
    branch_id: str | None = None
    active_profile: VoiceProfileModel | None = None
    profiles: list[VoiceProfileModel]
    samples: list[VoiceSampleModel]
    common_registers: list[str] = Field(default_factory=lambda: list(COMMON_REGISTERS))


class SaveVoiceProfileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    speech_rules: SpeechRulesModel
    applies_from: float | None = Field(default=None, allow_inf_nan=False)
    applies_until: float | None = Field(default=None, allow_inf_nan=False)
    profile_id: str | None = Field(default=None, max_length=120)


class CreateSampleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    line: str = Field(min_length=1, max_length=MAX_SAMPLE_LINE_CHARS)
    register_tag: str = Field(default="", max_length=MAX_REGISTER_TAG_CHARS)
    partner_entity_id: str | None = Field(default=None, max_length=120)
    note: str = Field(default="", max_length=MAX_SAMPLE_NOTE_CHARS)
    origin: SampleOrigin = SampleOrigin.AUTHOR
    pinned: bool = False
    source_text_id: str | None = Field(default=None, max_length=120)
    version_id: str | None = Field(default=None, max_length=120)


class UpdateSampleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    line: str | None = Field(default=None, min_length=1, max_length=MAX_SAMPLE_LINE_CHARS)
    register_tag: str | None = Field(default=None, max_length=MAX_REGISTER_TAG_CHARS)
    partner_entity_id: str | None = Field(default=None, max_length=120)
    clear_partner: bool = False
    note: str | None = Field(default=None, max_length=MAX_SAMPLE_NOTE_CHARS)
    status: SampleStatus | None = None
    pinned: bool | None = None


class HarvestedLineModel(BaseModel):
    line: str
    plan_id: str
    scene_title: str
    source_text_id: str | None = None
    version_id: str | None = None
    how: str
    already_saved: bool = False


class HarvestResponse(BaseModel):
    entity_id: str
    items: list[HarvestedLineModel]


class AuditionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    registers: list[Annotated[str, StringConstraints(max_length=MAX_REGISTER_TAG_CHARS)]] = Field(
        default_factory=list, max_length=6
    )
    situation: str = Field(default="", max_length=MAX_AUDITION_SITUATION_CHARS)
    partner_entity_id: str | None = Field(default=None, max_length=120)


class AuditionResponse(BaseModel):
    samples: list[VoiceSampleModel]
    model: str
    prompt_tokens: int
    completion_tokens: int


class SceneBeatModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(default="", max_length=80)
    text: str = Field(min_length=1, max_length=MAX_BEAT_TEXT_CHARS)
    speaker_registers: dict[
        Annotated[str, StringConstraints(max_length=120)],
        Annotated[str, StringConstraints(max_length=MAX_REGISTER_TAG_CHARS)],
    ] = Field(default_factory=dict, max_length=12)
    status: BeatStatus = BeatStatus.PLANNED


class SceneBeatSheetModel(BaseModel):
    id: str
    plan_id: str
    branch_id: str | None = None
    opening_bridge: str = ""
    beats: list[SceneBeatModel]
    show_details: list[str]
    keep_silent: list[str]
    updated_at: datetime


class SaveBeatSheetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    opening_bridge: str = Field(default="", max_length=600)
    beats: list[SceneBeatModel] = Field(default_factory=list, max_length=MAX_BEATS_PER_SCENE)
    show_details: list[str] = Field(default_factory=list, max_length=10)
    keep_silent: list[str] = Field(default_factory=list, max_length=12)


class GenerateBeatSheetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    words: int = Field(default=800, ge=150, le=3000)
    direction: str = Field(default="", max_length=2000)
    save: bool = True


class GenerateBeatSheetResponse(BaseModel):
    sheet: SceneBeatSheetModel
    model: str
    prompt_tokens: int
    completion_tokens: int


class PolishPatchSummaryModel(BaseModel):
    id: str
    quote: str
    replacement: str
    reason: str
    status: str


class PolishVoicesResponse(BaseModel):
    comment_id: str | None = None
    summary: str
    patches: list[PolishPatchSummaryModel]
    model: str
    prompt_tokens: int
    completion_tokens: int


def _profile_model(profile: CharacterVoiceProfile) -> VoiceProfileModel:
    return VoiceProfileModel(
        id=profile.id,
        entity_id=profile.entity_id,
        branch_id=profile.branch_id,
        applies_from=profile.applies_from,
        applies_until=profile.applies_until,
        speech_rules=SpeechRulesModel(**profile.speech_rules.as_dict()),
        updated_at=profile.updated_at,
    )


def _sample_model(sample: CharacterVoiceSample) -> VoiceSampleModel:
    return VoiceSampleModel(
        id=sample.id,
        entity_id=sample.entity_id,
        branch_id=sample.branch_id,
        line=sample.line,
        register_tag=sample.register_tag,
        partner_entity_id=sample.partner_entity_id,
        note=sample.note,
        origin=sample.origin,
        status=sample.status,
        pinned=sample.pinned,
        source_text_id=sample.source_text_id,
        version_id=sample.version_id,
        created_at=sample.created_at,
    )


def _harvest_model(item: HarvestedLine) -> HarvestedLineModel:
    return HarvestedLineModel(
        line=item.line,
        plan_id=item.plan_id,
        scene_title=item.scene_title,
        source_text_id=item.source_text_id,
        version_id=item.version_id,
        how=item.how,
        already_saved=item.already_saved,
    )


def _sheet_model(sheet: SceneBeatSheet) -> SceneBeatSheetModel:
    return SceneBeatSheetModel(
        id=sheet.id,
        plan_id=sheet.plan_id,
        branch_id=sheet.branch_id,
        opening_bridge=sheet.opening_bridge,
        beats=[
            SceneBeatModel(
                id=b.id,
                text=b.text,
                speaker_registers=dict(b.speaker_registers),
                status=b.status,
            )
            for b in sheet.beats
        ],
        show_details=list(sheet.show_details),
        keep_silent=list(sheet.keep_silent),
        updated_at=sheet.updated_at,
    )


def _estimate_model(est: SimpleEstimate) -> EstimateModel:
    sending = est.sending
    return EstimateModel(
        prompt_tokens=est.prompt_tokens,
        completion_tokens=est.completion_tokens,
        total_tokens=est.total,
        context_words=est.context_words,
        sending=SendingModel(**sending.as_dict()) if sending is not None else None,
    )


# ------------------------------------------------------------ Character Voice endpoints


@router.get("/entities/{entity_id}/voice")
async def get_character_voice(
    project_id: str,
    entity_id: str,
    scope: AccessScope = Depends(get_project_scope),
    service: CharacterVoiceService = Depends(get_voice_service),
) -> VoiceBundleModel:
    bundle = await service.get_voice(scope, scope.workspace_id or "", project_id, entity_id)
    return VoiceBundleModel(
        entity_id=bundle.entity_id,
        entity_name=bundle.entity_name,
        branch_id=bundle.branch_id,
        active_profile=_profile_model(bundle.active_profile) if bundle.active_profile else None,
        profiles=[_profile_model(p) for p in bundle.profiles],
        samples=[_sample_model(s) for s in bundle.samples],
    )


@router.put("/entities/{entity_id}/voice")
async def save_character_voice(
    project_id: str,
    entity_id: str,
    body: SaveVoiceProfileRequest,
    scope: AccessScope = Depends(require_project_scope),
    service: CharacterVoiceService = Depends(get_voice_service),
) -> VoiceProfileModel:
    saved = await service.save_voice(
        scope,
        scope.workspace_id or "",
        project_id,
        entity_id,
        speech_rules=SpeechRules(**body.speech_rules.model_dump()),
        applies_from=body.applies_from,
        applies_until=body.applies_until,
        profile_id=body.profile_id,
    )
    return _profile_model(saved)


@router.post("/entities/{entity_id}/voice/samples", status_code=status.HTTP_201_CREATED)
async def add_voice_sample(
    project_id: str,
    entity_id: str,
    body: CreateSampleRequest,
    scope: AccessScope = Depends(require_project_scope),
    service: CharacterVoiceService = Depends(get_voice_service),
) -> VoiceSampleModel:
    sample = await service.add_sample(
        scope,
        scope.workspace_id or "",
        project_id,
        entity_id,
        line=body.line,
        register_tag=body.register_tag,
        partner_entity_id=body.partner_entity_id,
        note=body.note,
        origin=body.origin,
        status=SampleStatus.KEPT,
        pinned=body.pinned,
        source_text_id=body.source_text_id,
        version_id=body.version_id,
    )
    return _sample_model(sample)


@router.patch("/voice-samples/{sample_id}")
async def update_voice_sample(
    project_id: str,
    sample_id: str,
    body: UpdateSampleRequest,
    scope: AccessScope = Depends(require_project_scope),
    service: CharacterVoiceService = Depends(get_voice_service),
) -> VoiceSampleModel:
    updated = await service.update_sample(
        scope,
        scope.workspace_id or "",
        project_id,
        sample_id,
        line=body.line,
        register_tag=body.register_tag,
        partner_entity_id=body.partner_entity_id,
        clear_partner=body.clear_partner,
        note=body.note,
        status=body.status,
        pinned=body.pinned,
    )
    return _sample_model(updated)


@router.delete("/voice-samples/{sample_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_voice_sample(
    project_id: str,
    sample_id: str,
    scope: AccessScope = Depends(require_project_scope),
    service: CharacterVoiceService = Depends(get_voice_service),
) -> None:
    await service.delete_sample(scope, scope.workspace_id or "", project_id, sample_id)


@router.get("/entities/{entity_id}/voice/harvest")
async def harvest_voice_samples(
    project_id: str,
    entity_id: str,
    limit: int = Query(default=40, ge=1, le=100),
    scope: AccessScope = Depends(get_project_scope),
    service: CharacterVoiceService = Depends(get_voice_service),
) -> HarvestResponse:
    items = await service.harvest_samples(
        scope, scope.workspace_id or "", project_id, entity_id, limit=limit
    )
    return HarvestResponse(entity_id=entity_id, items=[_harvest_model(item) for item in items])


@router.post("/entities/{entity_id}/voice/audition/estimate")
async def estimate_voice_audition(
    project_id: str,
    entity_id: str,
    body: AuditionRequest,
    scope: AccessScope = Depends(get_project_scope),
    service: CharacterVoiceService = Depends(get_voice_service),
) -> EstimateModel:
    est = await service.estimate_audition(
        scope,
        scope.workspace_id or "",
        project_id,
        entity_id,
        registers=body.registers,
        situation=body.situation,
        partner_entity_id=body.partner_entity_id,
    )
    return _estimate_model(est)


@router.post("/entities/{entity_id}/voice/audition")
async def run_voice_audition(
    project_id: str,
    entity_id: str,
    body: AuditionRequest,
    scope: AccessScope = Depends(require_project_scope),
    service: CharacterVoiceService = Depends(get_voice_service),
    confirmed: int | None = Depends(confirmed_tokens),
) -> AuditionResponse:
    outcome = await service.run_audition(
        scope,
        scope.workspace_id or "",
        project_id,
        entity_id,
        registers=body.registers,
        situation=body.situation,
        partner_entity_id=body.partner_entity_id,
        confirmed_tokens=confirmed,
    )
    return AuditionResponse(
        samples=[_sample_model(s) for s in outcome.samples],
        model=outcome.model,
        prompt_tokens=outcome.prompt_tokens,
        completion_tokens=outcome.completion_tokens,
    )


# ------------------------------------------------------------ Beat Sheet & Surgical Voice Polish


@router.get("/plan/{plan_id}/studio/beat-sheet")
async def get_beat_sheet(
    project_id: str,
    plan_id: str,
    scope: AccessScope = Depends(get_project_scope),
    service: BeatSheetService = Depends(get_beat_service),
) -> SceneBeatSheetModel | None:
    sheet = await service.get_sheet(scope, scope.workspace_id or "", project_id, plan_id)
    return _sheet_model(sheet) if sheet is not None else None


@router.put("/plan/{plan_id}/studio/beat-sheet")
async def save_beat_sheet(
    project_id: str,
    plan_id: str,
    body: SaveBeatSheetRequest,
    scope: AccessScope = Depends(require_project_scope),
    service: BeatSheetService = Depends(get_beat_service),
) -> SceneBeatSheetModel:
    saved = await service.save_sheet(
        scope,
        scope.workspace_id or "",
        project_id,
        plan_id,
        opening_bridge=body.opening_bridge,
        beats=[
            SceneBeat(
                id=b.id,
                text=b.text,
                speaker_registers=dict(b.speaker_registers),
                status=b.status,
            )
            for b in body.beats
        ],
        show_details=body.show_details,
        keep_silent=body.keep_silent,
    )
    return _sheet_model(saved)


@router.delete("/plan/{plan_id}/studio/beat-sheet", status_code=status.HTTP_204_NO_CONTENT)
async def delete_beat_sheet(
    project_id: str,
    plan_id: str,
    scope: AccessScope = Depends(require_project_scope),
    service: BeatSheetService = Depends(get_beat_service),
) -> None:
    await service.delete_sheet(scope, scope.workspace_id or "", project_id, plan_id)


@router.post("/plan/{plan_id}/studio/beat-sheet/estimate")
async def estimate_beat_sheet(
    project_id: str,
    plan_id: str,
    body: GenerateBeatSheetRequest,
    scope: AccessScope = Depends(get_project_scope),
    service: BeatSheetService = Depends(get_beat_service),
) -> EstimateModel:
    est = await service.estimate_generate(
        scope,
        scope.workspace_id or "",
        project_id,
        plan_id,
        words=body.words,
        direction=body.direction,
    )
    return _estimate_model(est)


@router.post("/plan/{plan_id}/studio/beat-sheet/generate")
async def generate_beat_sheet(
    project_id: str,
    plan_id: str,
    body: GenerateBeatSheetRequest,
    scope: AccessScope = Depends(require_project_scope),
    service: BeatSheetService = Depends(get_beat_service),
    confirmed: int | None = Depends(confirmed_tokens),
) -> GenerateBeatSheetResponse:
    outcome = await service.generate_sheet(
        scope,
        scope.workspace_id or "",
        project_id,
        plan_id,
        words=body.words,
        direction=body.direction,
        save=body.save,
        confirmed_tokens=confirmed,
    )
    return GenerateBeatSheetResponse(
        sheet=_sheet_model(outcome.sheet),
        model=outcome.model,
        prompt_tokens=outcome.prompt_tokens,
        completion_tokens=outcome.completion_tokens,
    )


@router.post("/plan/{plan_id}/studio/polish-voices/estimate")
async def estimate_polish_voices(
    project_id: str,
    plan_id: str,
    scope: AccessScope = Depends(get_project_scope),
    service: CharacterVoiceService = Depends(get_voice_service),
) -> EstimateModel:
    est = await service.estimate_polish_voices(scope, scope.workspace_id or "", project_id, plan_id)
    return _estimate_model(est)


@router.post("/plan/{plan_id}/studio/polish-voices")
async def polish_scene_voices(
    project_id: str,
    plan_id: str,
    scope: AccessScope = Depends(require_project_scope),
    service: CharacterVoiceService = Depends(get_voice_service),
    confirmed: int | None = Depends(confirmed_tokens),
) -> PolishVoicesResponse:
    outcome = await service.polish_scene_voices(
        scope,
        scope.workspace_id or "",
        project_id,
        plan_id,
        confirmed_tokens=confirmed,
    )
    return PolishVoicesResponse(
        comment_id=outcome.comment.id if outcome.comment is not None else None,
        summary=outcome.summary,
        patches=[
            PolishPatchSummaryModel(
                id=p.id,
                quote=p.anchor.quote,
                replacement=p.replacement,
                reason=p.reason,
                status=p.status.value,
            )
            for p in outcome.patches
        ],
        model=outcome.model,
        prompt_tokens=outcome.prompt_tokens,
        completion_tokens=outcome.completion_tokens,
    )


__all__ = ["router"]
