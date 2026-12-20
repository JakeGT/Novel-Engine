"""Which AI provider a request uses, within the person's limits, and how its use is recorded.

Shared by requests answered at once and by stored jobs (ADR-022). Hosted deployments use
the workspace's own key (no platform-funded inference); a self-hosted install uses the
operator's server key.
"""

from __future__ import annotations

from typing import Any

from backend.adapters.system import uuid7
from backend.core.config import Settings
from backend.domain.ai_routing import ModelRole, ReasoningEffort, is_custom_provider
from backend.domain.errors import CapabilityUnavailableError
from backend.domain.identity import AccessScope
from backend.domain.providers import (
    set_request_model,
    set_request_provider_spec,
    set_request_reasoning_effort,
    set_request_safety_scope,
)
from backend.domain.usage import UsageOutcome, UsageRecord
from backend.ports import AIUsage


def _coerce_role(role: ModelRole | str | None) -> ModelRole | None:
    if role is None:
        return None
    if isinstance(role, ModelRole):
        return role
    try:
        return ModelRole(role)
    except ValueError:
        return None


async def resolve_provider(
    *,
    settings: Settings,
    credentials: Any,
    usage: Any,
    scope: AccessScope,
    estimated_tokens: int = 0,
    idempotency_key: str | None = None,
    role: ModelRole | str | None = None,
    routing: Any = None,
) -> tuple[str | None, str | None, str | None, Any]:
    """Return (credential id, key, base url, usage sink) after checking limits and hosted AUP.

    ``role`` selects an optional project/workspace/env per-role override (ADR-029).
    ``estimated_tokens`` is what the work is expected to use, so a request that would run
    past a limit is refused before anything is sent. The sink takes an optional
    ``idempotency_key`` naming the one call it records, so the same call is never
    counted twice."""
    workspace_id = scope.workspace_id or ""
    project_id = scope.project_id or ""
    credential_id: str | None = None
    api_key: str | None = None
    provider_base_url: str | None = None
    provider = settings.AI_PROVIDER
    resolved_role = _coerce_role(role)
    active_routing = routing or getattr(credentials, "ai_routing", None)

    # Clear per-request overrides so an earlier call on the same task cannot bleed through.
    set_request_model(None)
    set_request_reasoning_effort(None)
    set_request_provider_spec(None)
    set_request_safety_scope(workspace_id, project_id)

    if active_routing is not None:
        await active_routing.ensure_aup_accepted(scope)
        call_route = await active_routing.resolve_for_call(scope, role=resolved_role)
        if call_route is not None:
            credential_id = call_route.credential_id
            api_key = call_route.api_key
            provider_base_url = call_route.base_url
            provider = call_route.provider_id
            set_request_model(call_route.model)
            set_request_reasoning_effort(call_route.reasoning_effort.value)
            set_request_provider_spec(call_route.custom_spec)
    elif settings.is_hosted:
        route = await credentials.resolve_route_for_use(scope, workspace_id)
        if route is None:
            raise CapabilityUnavailableError(
                "No provider credential is configured for this workspace."
            )
        credential_id, api_key = route.credential_id, route.api_key
        provider_base_url = route.provider.base_url
        provider = route.provider.id
        # The workspace's own choice of model, read by the gateway for this request.
        set_request_model(route.model)
        if is_custom_provider(route.provider.id):
            set_request_provider_spec(route.provider)
    else:
        # A self-hosted copy uses the operator's model, unless the workspace chose a model
        # on a computer it connected (SCN-002A) or an env-var role override (ADR-029).
        device_route = getattr(credentials, "device_route", None)
        route = await device_route(scope, workspace_id) if device_route is not None else None
        if route is not None:
            api_key, provider_base_url = route.api_key, route.provider.base_url
            provider = route.provider.id
            set_request_model(route.model)
        elif resolved_role is not None:
            from backend.services.ai_routing_service import _env_role_effort, _env_role_model

            env_model = _env_role_model(settings, resolved_role)
            env_effort = _env_role_effort(settings, resolved_role)
            if env_model:
                set_request_model(env_model)
            if env_effort is not ReasoningEffort.DEFAULT:
                set_request_reasoning_effort(env_effort.value)

    await usage.ensure_within_limits(
        workspace_id=workspace_id,
        actor_user_id=scope.actor_user_id,
        estimated_tokens=estimated_tokens,
        idempotency_key=idempotency_key,
    )

    async def sink(ai_usage: AIUsage, model: str, idempotency_key: str | None = None) -> None:
        await usage.record(
            UsageRecord(
                id=str(uuid7()),
                workspace_id=workspace_id,
                project_id=project_id or None,
                actor_user_id=scope.actor_user_id,
                provider=provider,
                model=model or "",
                requested_route=model or "",
                prompt_tokens=ai_usage.prompt_tokens,
                completion_tokens=ai_usage.completion_tokens,
                cached_prompt_tokens=ai_usage.cached_prompt_tokens,
                outcome=UsageOutcome.SUCCESS,
                # Only what the provider reported; None when it did not say.
                provider_cost_usd=getattr(ai_usage, "cost_usd", None),
                idempotency_key=idempotency_key,
            )
        )

    return credential_id, api_key, provider_base_url, sink


__all__ = ["resolve_provider"]
