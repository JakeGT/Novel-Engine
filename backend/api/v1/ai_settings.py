"""Which AI provider and model a workspace's assistant uses."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, ConfigDict, Field

from backend.api.auth import (
    get_access_scope,
    get_workspace_scope,
    require_scope,
    require_session,
    require_workspace_scope,
)
from backend.api.dependencies import get_container, get_credential_service, get_usage_service
from backend.container import Container
from backend.core.logging import log_event
from backend.domain.ai_routing import (
    MAX_BASE_URL_LENGTH,
    MAX_ENDPOINT_LABEL_LENGTH,
    ROLE_DESCRIPTIONS,
    ROLE_LABELS,
    CustomEndpoint,
    ModelRole,
    ReasoningEffort,
    ResolvedRoleRoute,
    RoleRouteSetting,
)
from backend.domain.content_safety import AupStatus
from backend.domain.errors import CapabilityUnavailableError
from backend.domain.identity import AccessScope
from backend.domain.providers import PROVIDERS
from backend.ports import AIProviderError
from backend.services.ai_routing_service import AiRoutingService
from backend.services.credential_service import MAX_MODEL_LENGTH, AiChoice, CredentialService
from backend.services.usage_service import MAX_ALLOWANCE, MIN_ALLOWANCE, ProviderUsageService

router = APIRouter(prefix="/ai", tags=["ai"])


def _routing(container: Container) -> AiRoutingService:
    svc: AiRoutingService | None = getattr(container, "ai_routing_service", None)
    if svc is None:
        raise CapabilityUnavailableError("AI routing is not available on this site.")
    return svc


class ProviderModel(BaseModel):
    id: str
    label: str
    # Where an owner creates a key for this provider.
    key_url: str
    # A starting suggestion, or null when the owner must choose a model.
    default_model: str | None
    note: str


class AiChoiceModel(BaseModel):
    # Null when no key is connected.
    provider: str | None
    # Null when a key is connected but no model has been chosen for it yet.
    model: str | None
    # True when an owner picked it; false when it follows from the only key connected.
    chosen: bool


class ChooseAiRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str = Field(min_length=1, max_length=80)
    model: str = Field(min_length=1, max_length=MAX_MODEL_LENGTH)


class ModelListModel(BaseModel):
    models: list[str]
    # False when the provider would not list its models; a name can still be typed.
    listed: bool


def _choice(choice: AiChoice) -> AiChoiceModel:
    return AiChoiceModel(provider=choice.provider, model=choice.model, chosen=choice.chosen)


@router.get("/providers", dependencies=[Depends(require_session)])
async def list_providers() -> list[ProviderModel]:
    return [
        ProviderModel(
            id=spec.id,
            label=spec.label,
            key_url=spec.key_url,
            default_model=spec.default_model,
            note=spec.note,
        )
        for spec in PROVIDERS
    ]


class SearchWhereModel(BaseModel):
    """Where an author's writing goes to be searchable by meaning. Set by whoever runs the
    site, not by a workspace's key, so every author is told the same."""

    # server: made on this site's own computer; service: sent to another company's
    # service; off: search by meaning is off, and passages are found by their words.
    kind: Literal["server", "service", "off"]
    # The service's name and host, when it is not this server.
    name: str | None = None
    host: str | None = None
    # Whether the search index for it is built and in use now.
    in_use: bool


logger = logging.getLogger(__name__)


def _search_where(container: Container) -> SearchWhereModel:
    embedder: Any = getattr(container, "multimodal_embedder", None)
    if embedder is None or not embedder.available():
        return SearchWhereModel(kind="off", in_use=False)
    searchable = getattr(container.vectors, "searchable", None)
    try:
        in_use = bool(searchable()) if searchable is not None else False
    except Exception as error:  # noqa: BLE001 - a store that cannot be read is "not in use", said plainly
        log_event(
            logger,
            "ai_settings.search_status_failed",
            level=logging.WARNING,
            error_type=type(error).__name__,
        )
        in_use = False
    where = getattr(embedder, "where_words_go", None)
    if where is None:
        return SearchWhereModel(kind="server", in_use=in_use)
    found = where()
    if found.kind == "server":
        return SearchWhereModel(kind="server", in_use=in_use)
    return SearchWhereModel(kind="service", name=found.name, host=found.host, in_use=in_use)


@router.get("/search", dependencies=[Depends(require_session)])
async def search_where(container: Container = Depends(get_container)) -> SearchWhereModel:
    # Reading the index's state touches the database without async; keep it off the loop.
    return await asyncio.to_thread(_search_where, container)


@router.get("/settings")
async def get_ai_settings(
    scope: AccessScope = Depends(get_workspace_scope),
    service: CredentialService = Depends(get_credential_service),
) -> AiChoiceModel:
    assert scope.workspace_id is not None
    return _choice(await service.ai_choice(scope, scope.workspace_id))


@router.put("/settings")
async def choose_ai(
    body: ChooseAiRequest,
    scope: AccessScope = Depends(require_workspace_scope),
    service: CredentialService = Depends(get_credential_service),
) -> AiChoiceModel:
    assert scope.workspace_id is not None
    return _choice(
        await service.choose_ai(scope, scope.workspace_id, provider=body.provider, model=body.model)
    )


@router.get("/models")
async def list_models(
    provider: str = Query(min_length=1, max_length=80),
    scope: AccessScope = Depends(get_workspace_scope),
    service: CredentialService = Depends(get_credential_service),
) -> ModelListModel:
    """The models the workspace's key for this provider can use, read from the provider."""
    assert scope.workspace_id is not None
    try:
        return ModelListModel(
            models=await service.list_models(scope, scope.workspace_id, provider), listed=True
        )
    except AIProviderError:
        # Some providers do not offer a list through this route; that is not an error
        # for the author, who can still type a model name.
        return ModelListModel(models=[], listed=False)


# --- Custom OpenAI-compatible endpoints (ADR-029) --------------------------------


class CustomEndpointModel(BaseModel):
    id: str
    provider_id: str
    label: str
    base_url: str
    structured_mode: Literal["schema", "prompted"]
    supports_images: bool
    supports_streaming: bool
    has_api_key: bool
    key_hint: str
    created_at: datetime
    updated_at: datetime


class CreateCustomEndpointRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=MAX_ENDPOINT_LABEL_LENGTH)
    base_url: str = Field(min_length=1, max_length=MAX_BASE_URL_LENGTH)
    structured_mode: Literal["schema", "prompted"] = "schema"
    supports_images: bool = False
    supports_streaming: bool = True
    api_key: str | None = Field(default=None, max_length=1000)


class UpdateCustomEndpointRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=MAX_ENDPOINT_LABEL_LENGTH)
    base_url: str = Field(min_length=1, max_length=MAX_BASE_URL_LENGTH)
    structured_mode: Literal["schema", "prompted"] = "schema"
    supports_images: bool = False
    supports_streaming: bool = True
    api_key: str | None = Field(default=None, max_length=1000)
    clear_api_key: bool = False


def _endpoint_model(ep: CustomEndpoint) -> CustomEndpointModel:
    return CustomEndpointModel(
        id=ep.id,
        provider_id=ep.provider_id,
        label=ep.label,
        base_url=ep.base_url,
        structured_mode="prompted" if ep.structured_mode == "prompted" else "schema",
        supports_images=ep.supports_images,
        supports_streaming=ep.supports_streaming,
        has_api_key=ep.has_api_key,
        key_hint=ep.key_hint,
        created_at=ep.created_at,
        updated_at=ep.updated_at,
    )


@router.get("/endpoints")
async def list_custom_endpoints(
    scope: AccessScope = Depends(get_workspace_scope),
    container: Container = Depends(get_container),
) -> list[CustomEndpointModel]:
    assert scope.workspace_id is not None
    items = await _routing(container).list_endpoints(scope, scope.workspace_id)
    return [_endpoint_model(item) for item in items]


@router.post("/endpoints", status_code=201)
async def create_custom_endpoint(
    body: CreateCustomEndpointRequest,
    scope: AccessScope = Depends(require_workspace_scope),
    container: Container = Depends(get_container),
) -> CustomEndpointModel:
    assert scope.workspace_id is not None
    created = await _routing(container).create_endpoint(
        scope,
        scope.workspace_id,
        label=body.label,
        base_url=body.base_url,
        structured_mode=body.structured_mode,
        supports_images=body.supports_images,
        supports_streaming=body.supports_streaming,
        api_key=body.api_key,
    )
    return _endpoint_model(created)


@router.put("/endpoints/{endpoint_id}")
async def update_custom_endpoint(
    body: UpdateCustomEndpointRequest,
    endpoint_id: str = Path(min_length=1, max_length=80),
    scope: AccessScope = Depends(require_workspace_scope),
    container: Container = Depends(get_container),
) -> CustomEndpointModel:
    assert scope.workspace_id is not None
    updated = await _routing(container).update_endpoint(
        scope,
        scope.workspace_id,
        endpoint_id,
        label=body.label,
        base_url=body.base_url,
        structured_mode=body.structured_mode,
        supports_images=body.supports_images,
        supports_streaming=body.supports_streaming,
        api_key=body.api_key,
        clear_api_key=body.clear_api_key,
    )
    return _endpoint_model(updated)


@router.delete("/endpoints/{endpoint_id}")
async def delete_custom_endpoint(
    endpoint_id: str = Path(min_length=1, max_length=80),
    scope: AccessScope = Depends(require_workspace_scope),
    container: Container = Depends(get_container),
) -> dict[str, bool]:
    assert scope.workspace_id is not None
    await _routing(container).delete_endpoint(scope, scope.workspace_id, endpoint_id)
    return {"deleted": True}


@router.get("/endpoints/{endpoint_id}/models")
async def list_custom_endpoint_models(
    endpoint_id: str = Path(min_length=1, max_length=80),
    scope: AccessScope = Depends(get_workspace_scope),
    container: Container = Depends(get_container),
) -> ModelListModel:
    assert scope.workspace_id is not None
    try:
        models = await _routing(container).list_endpoint_models(
            scope, scope.workspace_id, endpoint_id
        )
        return ModelListModel(models=models, listed=True)
    except AIProviderError:
        return ModelListModel(models=[], listed=False)


# --- Per-role routing (workspace & project, ADR-029) -----------------------------


class RoleDefinitionModel(BaseModel):
    role: ModelRole
    label: str
    description: str


class RoleRouteOverrideModel(BaseModel):
    role: ModelRole
    provider: str
    model: str
    reasoning_effort: ReasoningEffort
    source: str


class ResolvedRoleRouteModel(BaseModel):
    role: ModelRole
    provider: str | None
    provider_label: str
    model: str | None
    reasoning_effort: ReasoningEffort
    source: str


class RoleRoutesResponse(BaseModel):
    roles: list[RoleDefinitionModel]
    overrides: list[RoleRouteOverrideModel]
    resolved: list[ResolvedRoleRouteModel]


class SetRoleRouteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str = Field(min_length=1, max_length=80)
    model: str = Field(min_length=1, max_length=MAX_MODEL_LENGTH)
    reasoning_effort: ReasoningEffort = ReasoningEffort.DEFAULT


def _role_routes_response(
    overrides: list[RoleRouteSetting], resolved: list[ResolvedRoleRoute]
) -> RoleRoutesResponse:
    return RoleRoutesResponse(
        roles=[
            RoleDefinitionModel(
                role=role, label=ROLE_LABELS[role], description=ROLE_DESCRIPTIONS[role]
            )
            for role in ModelRole
        ],
        overrides=[
            RoleRouteOverrideModel(
                role=item.role,
                provider=item.provider,
                model=item.model,
                reasoning_effort=item.reasoning_effort,
                source=item.source,
            )
            for item in overrides
        ],
        resolved=[
            ResolvedRoleRouteModel(
                role=item.role,
                provider=item.provider,
                provider_label=item.provider_label,
                model=item.model,
                reasoning_effort=item.reasoning_effort,
                source=item.source,
            )
            for item in resolved
        ],
    )


@router.get("/roles")
async def get_workspace_role_routes(
    scope: AccessScope = Depends(get_workspace_scope),
    container: Container = Depends(get_container),
) -> RoleRoutesResponse:
    assert scope.workspace_id is not None
    overrides, resolved = await _routing(container).list_workspace_role_routes(
        scope, scope.workspace_id
    )
    return _role_routes_response(overrides, resolved)


@router.put("/roles/{role}")
async def set_workspace_role_route(
    role: ModelRole,
    body: SetRoleRouteRequest,
    scope: AccessScope = Depends(require_workspace_scope),
    container: Container = Depends(get_container),
) -> RoleRoutesResponse:
    assert scope.workspace_id is not None
    svc = _routing(container)
    await svc.set_workspace_role_route(
        scope,
        scope.workspace_id,
        role=role,
        provider=body.provider,
        model=body.model,
        reasoning_effort=body.reasoning_effort,
    )
    overrides, resolved = await svc.list_workspace_role_routes(scope, scope.workspace_id)
    return _role_routes_response(overrides, resolved)


@router.delete("/roles/{role}")
async def clear_workspace_role_route(
    role: ModelRole,
    scope: AccessScope = Depends(require_workspace_scope),
    container: Container = Depends(get_container),
) -> RoleRoutesResponse:
    assert scope.workspace_id is not None
    svc = _routing(container)
    await svc.clear_workspace_role_route(scope, scope.workspace_id, role=role)
    overrides, resolved = await svc.list_workspace_role_routes(scope, scope.workspace_id)
    return _role_routes_response(overrides, resolved)


@router.get("/projects/{project_id}/roles")
async def get_project_role_routes(
    project_id: str = Path(min_length=1, max_length=120),
    scope: AccessScope = Depends(get_workspace_scope),
    container: Container = Depends(get_container),
) -> RoleRoutesResponse:
    assert scope.workspace_id is not None
    overrides, resolved = await _routing(container).list_project_role_routes(
        scope, scope.workspace_id, project_id
    )
    return _role_routes_response(overrides, resolved)


@router.put("/projects/{project_id}/roles/{role}")
async def set_project_role_route(
    role: ModelRole,
    body: SetRoleRouteRequest,
    project_id: str = Path(min_length=1, max_length=120),
    scope: AccessScope = Depends(require_workspace_scope),
    container: Container = Depends(get_container),
) -> RoleRoutesResponse:
    assert scope.workspace_id is not None
    svc = _routing(container)
    await svc.set_project_role_route(
        scope,
        scope.workspace_id,
        project_id,
        role=role,
        provider=body.provider,
        model=body.model,
        reasoning_effort=body.reasoning_effort,
    )
    overrides, resolved = await svc.list_project_role_routes(scope, scope.workspace_id, project_id)
    return _role_routes_response(overrides, resolved)


@router.delete("/projects/{project_id}/roles/{role}")
async def clear_project_role_route(
    role: ModelRole,
    project_id: str = Path(min_length=1, max_length=120),
    scope: AccessScope = Depends(require_workspace_scope),
    container: Container = Depends(get_container),
) -> RoleRoutesResponse:
    assert scope.workspace_id is not None
    svc = _routing(container)
    await svc.clear_project_role_route(scope, scope.workspace_id, project_id, role=role)
    overrides, resolved = await svc.list_project_role_routes(scope, scope.workspace_id, project_id)
    return _role_routes_response(overrides, resolved)


# --- Hosted 18+/AUP gate (ADR-029) -----------------------------------------------


class AupStatusModel(BaseModel):
    required: bool
    version: str
    accepted: bool
    accepted_at: datetime | None
    summary: str


def _aup_model(status: AupStatus) -> AupStatusModel:
    return AupStatusModel(
        required=status.required,
        version=status.version,
        accepted=status.accepted,
        accepted_at=status.accepted_at,
        summary=status.summary,
    )


@router.get("/aup")
async def get_aup_status(
    scope: AccessScope = Depends(get_access_scope),
    container: Container = Depends(get_container),
) -> AupStatusModel:
    return _aup_model(await _routing(container).aup_status(scope))


@router.post("/aup/accept")
async def accept_aup(
    scope: AccessScope = Depends(require_scope),
    container: Container = Depends(get_container),
) -> AupStatusModel:
    return _aup_model(await _routing(container).accept_aup(scope))


class AllowanceModel(BaseModel):
    # How long the allowance covers, in hours.
    period_hours: int
    # The limit in force for one person; null when there is none.
    limit_tokens: int | None
    # What the signed-in person has used in the period.
    used_tokens: int
    requests: int
    # What an owner chose for this workspace, if anything, and the site's own ceiling.
    workspace_limit_tokens: int | None
    site_limit_tokens: int | None
    # What the provider reported the period's calls cost, in US dollars; null when it
    # reported none (OpenRouter does; prices are never worked out here).
    cost_usd: float | None = None


class SetAllowanceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Null removes the workspace's own limit, leaving the site's.
    daily_tokens: int | None = Field(default=None, ge=MIN_ALLOWANCE, le=MAX_ALLOWANCE)


async def _allowance(usage: ProviderUsageService, scope: AccessScope) -> AllowanceModel:
    found = await usage.allowance(
        workspace_id=scope.workspace_id or "", actor_user_id=scope.actor_user_id
    )
    return AllowanceModel(
        period_hours=max(1, found.period_seconds // 3600),
        limit_tokens=found.limit_tokens,
        used_tokens=found.used_tokens,
        requests=found.requests,
        workspace_limit_tokens=found.workspace_limit_tokens,
        site_limit_tokens=found.site_limit_tokens,
        cost_usd=found.cost_usd,
    )


@router.get("/usage")
async def get_allowance(
    scope: AccessScope = Depends(get_workspace_scope),
    credentials: CredentialService = Depends(get_credential_service),
    usage: ProviderUsageService = Depends(get_usage_service),
) -> AllowanceModel:
    """What the signed-in person has spent of their assistant allowance, before they spend more."""
    assert scope.workspace_id is not None
    await credentials.require_use(scope, scope.workspace_id)
    return await _allowance(usage, scope)


@router.put("/usage")
async def set_allowance(
    body: SetAllowanceRequest,
    scope: AccessScope = Depends(require_workspace_scope),
    credentials: CredentialService = Depends(get_credential_service),
    usage: ProviderUsageService = Depends(get_usage_service),
) -> AllowanceModel:
    """An owner sets how much each person may spend through the workspace's key in a day."""
    assert scope.workspace_id is not None
    await credentials.require_admin(scope, scope.workspace_id)
    await usage.set_allowance(
        workspace_id=scope.workspace_id,
        daily_tokens=body.daily_tokens,
        actor_user_id=scope.actor_user_id,
    )
    return await _allowance(usage, scope)
