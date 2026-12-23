"""Application service for per-role AI routing, custom OpenAI-compatible endpoints, and hosted AUP (ADR-029)."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Any

from backend.adapters.system import uuid7
from backend.core.config import Settings
from backend.core.ssrf import UnsafeOutboundURLError, validate_outbound_url
from backend.domain.ai_routing import (
    MAX_BASE_URL_LENGTH,
    MAX_ENDPOINT_LABEL_LENGTH,
    CustomEndpoint,
    ModelRole,
    ReasoningEffort,
    ResolvedRoleRoute,
    RoleRouteSetting,
    custom_endpoint_id,
    is_custom_provider,
)
from backend.domain.connector import MY_COMPUTER, MY_COMPUTER_LABEL
from backend.domain.content_safety import (
    DEFAULT_AUP_SUMMARY,
    AupAcceptanceRequiredError,
    AupStatus,
)
from backend.domain.errors import CapabilityUnavailableError, NotFoundError, ValidationError
from backend.domain.identity import AccessScope, AuthMode
from backend.domain.providers import ProviderSpec, StructuredMode, provider_spec
from backend.domain.tenancy import Permission
from backend.services.credential_service import MAX_MODEL_LENGTH, ProviderRoute

_MODEL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]*$")


@dataclass(frozen=True)
class CallRoute:
    """Resolved execution route for one AI call, including optional reasoning effort."""

    credential_id: str | None
    api_key: str | None
    provider_id: str
    provider_label: str
    base_url: str | None
    model: str | None
    reasoning_effort: ReasoningEffort = ReasoningEffort.DEFAULT
    custom_spec: ProviderSpec | None = None
    source: str = "default"


def _custom_provider_spec(endpoint: CustomEndpoint) -> ProviderSpec:
    return ProviderSpec(
        id=endpoint.provider_id,
        label=endpoint.label,
        base_url=endpoint.base_url,
        structured=(
            StructuredMode.PROMPTED
            if endpoint.structured_mode == StructuredMode.PROMPTED.value
            else StructuredMode.SCHEMA
        ),
        key_url="",
        default_model=None,
        supports_images=endpoint.supports_images,
        supports_streaming=endpoint.supports_streaming,
    )


def _env_role_model(settings: Settings, role: ModelRole | None) -> str:
    if role is None:
        return ""
    mapping = {
        ModelRole.DRAFT: settings.AI_MODEL_DRAFT,
        ModelRole.AGENT: settings.AI_MODEL_AGENT,
        ModelRole.CHECK: settings.AI_MODEL_CHECK,
        ModelRole.EXTRACT: settings.AI_MODEL_EXTRACT,
        ModelRole.VISION: settings.AI_MODEL_VISION,
    }
    return (mapping.get(role) or "").strip()


def _env_role_effort(settings: Settings, role: ModelRole | None) -> ReasoningEffort:
    if role is None:
        return ReasoningEffort.DEFAULT
    mapping = {
        ModelRole.DRAFT: settings.AI_REASONING_EFFORT_DRAFT,
        ModelRole.AGENT: settings.AI_REASONING_EFFORT_AGENT,
        ModelRole.CHECK: settings.AI_REASONING_EFFORT_CHECK,
        ModelRole.EXTRACT: settings.AI_REASONING_EFFORT_EXTRACT,
        ModelRole.VISION: settings.AI_REASONING_EFFORT_VISION,
    }
    raw = (mapping.get(role) or "default").strip().lower()
    try:
        return ReasoningEffort(raw)
    except ValueError:
        return ReasoningEffort.DEFAULT


class AiRoutingService:
    """Coordinates workspace custom endpoints, cascading role routes, and hosted AUP gating."""

    def __init__(
        self,
        store: Any,
        *,
        settings: Settings,
        tenancy: Any,
        credentials: Any,
        ai: Any = None,
        devices: Any = None,
    ) -> None:
        self._store = store
        self._settings = settings
        self._tenancy = tenancy
        self._credentials = credentials
        self._ai = ai
        self._devices = devices

    def attach_devices(self, devices: Any) -> None:
        self._devices = devices

    async def _require_admin(self, scope: AccessScope, workspace_id: str) -> None:
        if scope.auth_mode == AuthMode.LOCAL:
            return
        await self._tenancy.require_permission(scope, workspace_id, Permission.WORKSPACE_ADMIN)

    async def _require_use(self, scope: AccessScope, workspace_id: str) -> None:
        if scope.auth_mode == AuthMode.LOCAL:
            return
        await self._tenancy.require_permission(scope, workspace_id, Permission.PROJECT_WRITE)

    async def _require_project_write(
        self, scope: AccessScope, workspace_id: str, project_id: str
    ) -> None:
        if scope.auth_mode == AuthMode.LOCAL:
            return
        await self._tenancy.require_project(
            scope, workspace_id, project_id, Permission.PROJECT_WRITE
        )

    async def _require_project_read(
        self, scope: AccessScope, workspace_id: str, project_id: str
    ) -> None:
        if scope.auth_mode == AuthMode.LOCAL:
            return
        await self._tenancy.require_project(
            scope, workspace_id, project_id, Permission.PROJECT_READ
        )

    async def _validate_base_url(self, base_url: str) -> str:
        raw = base_url.strip()
        if not raw or len(raw) > MAX_BASE_URL_LENGTH:
            raise ValidationError("Enter an endpoint URL up to 500 characters.")
        allow_local = not self._settings.is_hosted
        try:
            cleaned = await asyncio.to_thread(
                validate_outbound_url,
                raw,
                allow_http=allow_local,
                allow_private=allow_local,
            )
        except UnsafeOutboundURLError as error:
            raise ValidationError(str(error)) from None
        return cleaned.rstrip("/")

    @staticmethod
    def _validate_label(label: str) -> str:
        cleaned = " ".join(label.split()).strip()
        if not cleaned or len(cleaned) > MAX_ENDPOINT_LABEL_LENGTH:
            raise ValidationError(
                f"Give this endpoint a short name (1 to {MAX_ENDPOINT_LABEL_LENGTH} characters)."
            )
        return cleaned

    @staticmethod
    def _validate_structured_mode(mode: str) -> str:
        cleaned = (mode or "schema").strip().lower()
        if cleaned not in (StructuredMode.SCHEMA.value, StructuredMode.PROMPTED.value):
            raise ValidationError("Structured output mode must be 'schema' or 'prompted'.")
        return cleaned

    @staticmethod
    def _validate_model_name(model: str) -> str:
        cleaned = model.strip()
        if not cleaned or len(cleaned) > MAX_MODEL_LENGTH or not _MODEL_NAME.match(cleaned):
            raise ValidationError("That does not look like a model name.")
        return cleaned

    # --- Custom endpoints CRUD ----------------------------------------------------

    async def list_endpoints(self, scope: AccessScope, workspace_id: str) -> list[CustomEndpoint]:
        await self._require_use(scope, workspace_id)
        items: list[CustomEndpoint] = await self._store.list_endpoints(workspace_id)
        return items

    async def create_endpoint(
        self,
        scope: AccessScope,
        workspace_id: str,
        *,
        label: str,
        base_url: str,
        structured_mode: str = "schema",
        supports_images: bool = False,
        supports_streaming: bool = True,
        api_key: str | None = None,
    ) -> CustomEndpoint:
        await self._require_admin(scope, workspace_id)
        clean_label = self._validate_label(label)
        clean_url = await self._validate_base_url(base_url)
        clean_mode = self._validate_structured_mode(structured_mode)
        clean_key = (api_key or "").strip() or None
        endpoint_id = f"ep_{uuid7()}"
        created: CustomEndpoint = await self._store.create_endpoint(
            workspace_id=workspace_id,
            endpoint_id=endpoint_id,
            label=clean_label,
            base_url=clean_url,
            structured_mode=clean_mode,
            supports_images=bool(supports_images),
            supports_streaming=bool(supports_streaming),
            api_key=clean_key,
            actor_user_id=scope.actor_user_id,
        )
        if self._tenancy is not None:
            await self._tenancy.record_workspace_audit(
                scope,
                workspace_id=workspace_id,
                action="ai.endpoint_created",
                target_type="ai_endpoint",
                target_id=created.id,
                detail={"label": clean_label, "has_api_key": created.has_api_key},
            )
        return created

    async def update_endpoint(
        self,
        scope: AccessScope,
        workspace_id: str,
        endpoint_id: str,
        *,
        label: str,
        base_url: str,
        structured_mode: str = "schema",
        supports_images: bool = False,
        supports_streaming: bool = True,
        api_key: str | None = None,
        clear_api_key: bool = False,
    ) -> CustomEndpoint:
        await self._require_admin(scope, workspace_id)
        clean_label = self._validate_label(label)
        clean_url = await self._validate_base_url(base_url)
        clean_mode = self._validate_structured_mode(structured_mode)
        clean_key = (api_key or "").strip() or None
        updated: CustomEndpoint | None = await self._store.update_endpoint(
            workspace_id=workspace_id,
            endpoint_id=endpoint_id,
            label=clean_label,
            base_url=clean_url,
            structured_mode=clean_mode,
            supports_images=bool(supports_images),
            supports_streaming=bool(supports_streaming),
            api_key=clean_key,
            clear_api_key=clear_api_key,
        )
        if updated is None:
            raise NotFoundError("Custom endpoint not found.")
        if self._tenancy is not None:
            await self._tenancy.record_workspace_audit(
                scope,
                workspace_id=workspace_id,
                action="ai.endpoint_updated",
                target_type="ai_endpoint",
                target_id=endpoint_id,
                detail={"label": clean_label, "has_api_key": updated.has_api_key},
            )
        return updated

    async def delete_endpoint(
        self, scope: AccessScope, workspace_id: str, endpoint_id: str
    ) -> bool:
        await self._require_admin(scope, workspace_id)
        deleted = bool(await self._store.delete_endpoint(workspace_id, endpoint_id))
        if not deleted:
            raise NotFoundError("Custom endpoint not found.")
        if self._tenancy is not None:
            await self._tenancy.record_workspace_audit(
                scope,
                workspace_id=workspace_id,
                action="ai.endpoint_deleted",
                target_type="ai_endpoint",
                target_id=endpoint_id,
                detail={},
            )
        return True

    async def list_endpoint_models(
        self, scope: AccessScope, workspace_id: str, endpoint_id: str
    ) -> list[str]:
        await self._require_use(scope, workspace_id)
        resolved = await self._store.resolve_endpoint_secret(workspace_id, endpoint_id)
        if resolved is None:
            raise NotFoundError("Custom endpoint not found.")
        if self._ai is None:
            return []
        endpoint, secret = resolved
        safe_url = await self._validate_base_url(endpoint.base_url)
        models: list[str] = await self._ai.list_models(
            api_key=secret or "not-needed", base_url=safe_url
        )
        return models

    # --- Role routes (workspace & project) ----------------------------------------

    async def _validate_provider_available(self, workspace_id: str, provider: str) -> None:
        if provider == MY_COMPUTER:
            return
        if is_custom_provider(provider):
            ep_id = custom_endpoint_id(provider)
            if not ep_id or await self._store.get_endpoint(workspace_id, ep_id) is None:
                raise ValidationError("That custom endpoint was not found in this workspace.")
            return
        if provider_spec(provider) is None:
            raise ValidationError("Unknown AI provider.")
        if self._settings.is_hosted and self._credentials is not None:
            active = await self._credentials._active_by_provider(workspace_id)
            if provider not in active:
                raise ValidationError("Connect a key for that provider first.")

    async def _resolve_all_roles(
        self,
        scope: AccessScope,
        workspace_id: str,
        *,
        project_id: str | None = None,
        project_routes: list[RoleRouteSetting] | None = None,
        workspace_routes: list[RoleRouteSetting] | None = None,
    ) -> list[ResolvedRoleRoute]:
        """Resolve all 5 task roles in one batched pass (eliminates N+1 queries)."""
        ws_list = (
            workspace_routes
            if workspace_routes is not None
            else await self._store.list_workspace_role_routes(workspace_id)
        )
        proj_list = (
            project_routes
            if project_routes is not None
            else (
                await self._store.list_project_role_routes(workspace_id, project_id)
                if project_id
                else []
            )
        )
        by_ws = {item.role: item for item in ws_list}
        by_proj = {item.role: item for item in proj_list}
        endpoints = {ep.id: ep.label for ep in await self._store.list_endpoints(workspace_id)}
        choice = (
            await self._credentials.ai_choice(scope, workspace_id)
            if self._credentials is not None
            else None
        )

        def label_for(provider: str | None) -> str:
            if not provider:
                return ""
            if provider == MY_COMPUTER:
                return MY_COMPUTER_LABEL
            if is_custom_provider(provider):
                ep_id = custom_endpoint_id(provider)
                return endpoints.get(ep_id or "", "Custom endpoint")
            spec = provider_spec(provider)
            return spec.label if spec is not None else provider

        out: list[ResolvedRoleRoute] = []
        for role in ModelRole:
            override = by_proj.get(role) or by_ws.get(role)
            if override is not None:
                out.append(
                    ResolvedRoleRoute(
                        role=role,
                        provider=override.provider,
                        provider_label=label_for(override.provider),
                        model=override.model,
                        reasoning_effort=override.reasoning_effort,
                        source=override.source,
                    )
                )
                continue
            if self._settings.is_hosted or (choice and choice.provider == MY_COMPUTER):
                if choice is None or not choice.provider:
                    out.append(ResolvedRoleRoute(role=role, source="none"))
                else:
                    out.append(
                        ResolvedRoleRoute(
                            role=role,
                            provider=choice.provider,
                            provider_label=label_for(choice.provider),
                            model=choice.model,
                            reasoning_effort=ReasoningEffort.DEFAULT,
                            source="default",
                        )
                    )
                continue
            env_model = _env_role_model(self._settings, role)
            env_effort = _env_role_effort(self._settings, role)
            out.append(
                ResolvedRoleRoute(
                    role=role,
                    provider=self._settings.AI_PROVIDER,
                    provider_label=label_for(self._settings.AI_PROVIDER),
                    model=env_model or self._settings.AI_MODEL,
                    reasoning_effort=env_effort,
                    source="env" if env_model else "default",
                )
            )
        return out

    async def list_workspace_role_routes(
        self, scope: AccessScope, workspace_id: str
    ) -> tuple[list[RoleRouteSetting], list[ResolvedRoleRoute]]:
        await self._require_use(scope, workspace_id)
        explicit: list[RoleRouteSetting] = await self._store.list_workspace_role_routes(
            workspace_id
        )
        resolved = await self._resolve_all_roles(scope, workspace_id, workspace_routes=explicit)
        return explicit, resolved

    async def set_workspace_role_route(
        self,
        scope: AccessScope,
        workspace_id: str,
        *,
        role: ModelRole,
        provider: str,
        model: str,
        reasoning_effort: ReasoningEffort = ReasoningEffort.DEFAULT,
    ) -> RoleRouteSetting:
        await self._require_admin(scope, workspace_id)
        clean_model = self._validate_model_name(model)
        await self._validate_provider_available(workspace_id, provider)
        saved: RoleRouteSetting = await self._store.set_workspace_role_route(
            workspace_id=workspace_id,
            role=role,
            provider=provider,
            model=clean_model,
            reasoning_effort=reasoning_effort,
            actor_user_id=scope.actor_user_id,
        )
        if self._tenancy is not None:
            await self._tenancy.record_workspace_audit(
                scope,
                workspace_id=workspace_id,
                action="ai.role_route_set",
                target_type="workspace",
                target_id=workspace_id,
                detail={
                    "role": role.value,
                    "provider": provider,
                    "model": clean_model,
                    "reasoning_effort": reasoning_effort.value,
                },
            )
        return saved

    async def clear_workspace_role_route(
        self, scope: AccessScope, workspace_id: str, *, role: ModelRole
    ) -> bool:
        await self._require_admin(scope, workspace_id)
        cleared = bool(await self._store.delete_workspace_role_route(workspace_id, role))
        if cleared and self._tenancy is not None:
            await self._tenancy.record_workspace_audit(
                scope,
                workspace_id=workspace_id,
                action="ai.role_route_cleared",
                target_type="workspace",
                target_id=workspace_id,
                detail={"role": role.value},
            )
        return cleared

    async def list_project_role_routes(
        self, scope: AccessScope, workspace_id: str, project_id: str
    ) -> tuple[list[RoleRouteSetting], list[ResolvedRoleRoute]]:
        await self._require_project_read(scope, workspace_id, project_id)
        explicit: list[RoleRouteSetting] = await self._store.list_project_role_routes(
            workspace_id, project_id
        )
        resolved = await self._resolve_all_roles(
            scope, workspace_id, project_id=project_id, project_routes=explicit
        )
        return explicit, resolved

    async def set_project_role_route(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        role: ModelRole,
        provider: str,
        model: str,
        reasoning_effort: ReasoningEffort = ReasoningEffort.DEFAULT,
    ) -> RoleRouteSetting:
        await self._require_project_write(scope, workspace_id, project_id)
        clean_model = self._validate_model_name(model)
        await self._validate_provider_available(workspace_id, provider)
        saved: RoleRouteSetting = await self._store.set_project_role_route(
            workspace_id=workspace_id,
            project_id=project_id,
            role=role,
            provider=provider,
            model=clean_model,
            reasoning_effort=reasoning_effort,
            actor_user_id=scope.actor_user_id,
        )
        return saved

    async def clear_project_role_route(
        self, scope: AccessScope, workspace_id: str, project_id: str, *, role: ModelRole
    ) -> bool:
        await self._require_project_write(scope, workspace_id, project_id)
        return bool(await self._store.delete_project_role_route(workspace_id, project_id, role))

    # --- Resolution cascade -------------------------------------------------------

    async def _pick_override(
        self, workspace_id: str, project_id: str | None, role: ModelRole | None
    ) -> RoleRouteSetting | None:
        if role is None:
            return None
        if project_id:
            for item in await self._store.list_project_role_routes(workspace_id, project_id):
                if item.role == role:
                    return item
        for item in await self._store.list_workspace_role_routes(workspace_id):
            if item.role == role:
                return item
        return None

    async def _provider_label(self, workspace_id: str, provider: str | None) -> str:
        if not provider:
            return ""
        if provider == MY_COMPUTER:
            return MY_COMPUTER_LABEL
        if is_custom_provider(provider):
            ep_id = custom_endpoint_id(provider)
            if ep_id:
                ep = await self._store.get_endpoint(workspace_id, ep_id)
                if ep is not None:
                    return ep.label
            return "Custom endpoint"
        spec = provider_spec(provider)
        return spec.label if spec is not None else provider

    async def resolve_role_metadata(
        self,
        scope: AccessScope,
        workspace_id: str,
        *,
        project_id: str | None = None,
        role: ModelRole,
    ) -> ResolvedRoleRoute:
        """Non-secret preview of which provider, model, and effort a role resolves to."""
        override = await self._pick_override(workspace_id, project_id, role)
        if override is not None:
            return ResolvedRoleRoute(
                role=role,
                provider=override.provider,
                provider_label=await self._provider_label(workspace_id, override.provider),
                model=override.model,
                reasoning_effort=override.reasoning_effort,
                source=override.source,
            )
        choice = (
            await self._credentials.ai_choice(scope, workspace_id)
            if self._credentials is not None
            else None
        )
        if self._settings.is_hosted or (choice and choice.provider == MY_COMPUTER):
            if choice is None or not choice.provider:
                return ResolvedRoleRoute(role=role, source="none")
            return ResolvedRoleRoute(
                role=role,
                provider=choice.provider,
                provider_label=await self._provider_label(workspace_id, choice.provider),
                model=choice.model,
                reasoning_effort=ReasoningEffort.DEFAULT,
                source="default",
            )
        env_model = _env_role_model(self._settings, role)
        env_effort = _env_role_effort(self._settings, role)
        if env_model:
            return ResolvedRoleRoute(
                role=role,
                provider=self._settings.AI_PROVIDER,
                provider_label=await self._provider_label(workspace_id, self._settings.AI_PROVIDER),
                model=env_model,
                reasoning_effort=env_effort,
                source="env",
            )
        return ResolvedRoleRoute(
            role=role,
            provider=self._settings.AI_PROVIDER,
            provider_label=await self._provider_label(workspace_id, self._settings.AI_PROVIDER),
            model=self._settings.AI_MODEL,
            reasoning_effort=env_effort,
            source="default",
        )

    async def resolve_for_call(
        self,
        scope: AccessScope,
        *,
        role: ModelRole | None = None,
    ) -> CallRoute | None:
        """Resolve execution credentials, URL, model, and reasoning effort for an AI call.

        Returns ``None`` when no role override applies in self-hosted mode (telling
        ``resolve_provider`` to fall back to the server's default client).
        """
        workspace_id = scope.workspace_id or ""
        project_id = scope.project_id or None
        override = await self._pick_override(workspace_id, project_id, role)
        if override is not None:
            return await self._materialize_override(scope, workspace_id, override)
        if self._settings.is_hosted:
            if self._credentials is None:
                raise CapabilityUnavailableError(
                    "No provider credential is configured for this workspace."
                )
            route: ProviderRoute | None = await self._credentials.resolve_route_for_use(
                scope, workspace_id
            )
            if route is None:
                raise CapabilityUnavailableError(
                    "No provider credential is configured for this workspace."
                )
            custom_spec = route.provider if is_custom_provider(route.provider.id) else None
            base_url = route.provider.base_url
            if custom_spec is not None:
                base_url = await self._validate_base_url(base_url)
            return CallRoute(
                credential_id=route.credential_id,
                api_key=route.api_key,
                provider_id=route.provider.id,
                provider_label=route.provider.label,
                base_url=base_url,
                model=route.model,
                reasoning_effort=ReasoningEffort.DEFAULT,
                custom_spec=custom_spec,
                source="default",
            )
        # Local/self-hosted: check connected computer first, then env role override.
        if self._credentials is not None:
            device_route = getattr(self._credentials, "device_route", None)
            if device_route is not None:
                route = await device_route(scope, workspace_id)
                if route is not None:
                    return CallRoute(
                        credential_id=route.credential_id,
                        api_key=route.api_key,
                        provider_id=route.provider.id,
                        provider_label=route.provider.label,
                        base_url=route.provider.base_url,
                        model=route.model,
                        reasoning_effort=_env_role_effort(self._settings, role),
                        source="default",
                    )
        env_model = _env_role_model(self._settings, role)
        env_effort = _env_role_effort(self._settings, role)
        if env_model or env_effort is not ReasoningEffort.DEFAULT:
            return CallRoute(
                credential_id=None,
                api_key=None,
                provider_id=self._settings.AI_PROVIDER,
                provider_label=self._settings.AI_PROVIDER,
                base_url=None,
                model=env_model or self._settings.AI_MODEL,
                reasoning_effort=env_effort,
                source="env",
            )
        return None

    async def _materialize_override(
        self, scope: AccessScope, workspace_id: str, override: RoleRouteSetting
    ) -> CallRoute:
        provider = override.provider
        if provider == MY_COMPUTER:
            if self._devices is None:
                raise CapabilityUnavailableError("No local computer connector is available.")
            device_route: ProviderRoute | None = await self._devices.route(
                scope, workspace_id, model_override=override.model
            )
            if device_route is None:
                raise CapabilityUnavailableError(
                    "Connect a computer first to use it for this role."
                )
            return CallRoute(
                credential_id=device_route.credential_id,
                api_key=device_route.api_key,
                provider_id=device_route.provider.id,
                provider_label=MY_COMPUTER_LABEL,
                base_url=device_route.provider.base_url,
                model=override.model,
                reasoning_effort=override.reasoning_effort,
                source=override.source,
            )
        if is_custom_provider(provider):
            ep_id = custom_endpoint_id(provider)
            resolved = (
                await self._store.resolve_endpoint_secret(workspace_id, ep_id) if ep_id else None
            )
            if resolved is None:
                raise CapabilityUnavailableError(
                    "The custom endpoint chosen for this role no longer exists."
                )
            endpoint, secret = resolved
            safe_url = await self._validate_base_url(endpoint.base_url)
            custom_spec = _custom_provider_spec(endpoint)
            return CallRoute(
                credential_id=f"endpoint:{endpoint.id}",
                api_key=secret or "not-needed",
                provider_id=custom_spec.id,
                provider_label=endpoint.label,
                base_url=safe_url,
                model=override.model,
                reasoning_effort=override.reasoning_effort,
                custom_spec=custom_spec,
                source=override.source,
            )
        spec = provider_spec(provider)
        if spec is None:
            raise CapabilityUnavailableError(f"Unknown AI provider {provider!r}.")
        if self._credentials is not None:
            active = await self._credentials._active_by_provider(workspace_id)
            credential = active.get(provider)
            if credential is not None:
                plaintext = await self._credentials.resolve_for_use(
                    scope, workspace_id, credential.id
                )
                return CallRoute(
                    credential_id=credential.id,
                    api_key=plaintext,
                    provider_id=spec.id,
                    provider_label=spec.label,
                    base_url=spec.base_url,
                    model=override.model,
                    reasoning_effort=override.reasoning_effort,
                    source=override.source,
                )
        if not self._settings.is_hosted and self._settings.AI_PROVIDER == provider:
            return CallRoute(
                credential_id=None,
                api_key=None,
                provider_id=spec.id,
                provider_label=spec.label,
                base_url=None,
                model=override.model,
                reasoning_effort=override.reasoning_effort,
                source=override.source,
            )
        raise CapabilityUnavailableError(
            f"No active API key is connected for {spec.label} (needed for {override.role.value})."
        )

    # --- Hosted 18+/AUP gate ------------------------------------------------------

    def _aup_summary(self) -> str:
        return self._settings.HOSTED_AUP_SUMMARY.strip() or DEFAULT_AUP_SUMMARY

    async def aup_status(self, scope: AccessScope) -> AupStatus:
        required = bool(self._settings.is_hosted and self._settings.HOSTED_AUP_REQUIRED)
        version = self._settings.HOSTED_AUP_VERSION
        if not required:
            return AupStatus(
                required=False,
                version=version,
                accepted=True,
                accepted_at=None,
                summary=self._aup_summary(),
            )
        accepted_at = await self._store.get_aup_acceptance(scope.actor_user_id, version)
        return AupStatus(
            required=True,
            version=version,
            accepted=accepted_at is not None,
            accepted_at=accepted_at,
            summary=self._aup_summary(),
        )

    async def accept_aup(self, scope: AccessScope) -> AupStatus:
        version = self._settings.HOSTED_AUP_VERSION
        accepted_at = await self._store.record_aup_acceptance(scope.actor_user_id, version)
        return AupStatus(
            required=bool(self._settings.is_hosted and self._settings.HOSTED_AUP_REQUIRED),
            version=version,
            accepted=True,
            accepted_at=accepted_at,
            summary=self._aup_summary(),
        )

    async def ensure_aup_accepted(self, scope: AccessScope) -> None:
        if not (self._settings.is_hosted and self._settings.HOSTED_AUP_REQUIRED):
            return
        version = self._settings.HOSTED_AUP_VERSION
        accepted_at = await self._store.get_aup_acceptance(scope.actor_user_id, version)
        if accepted_at is None:
            raise AupAcceptanceRequiredError(version=version, summary=self._aup_summary())


__all__ = ["AiRoutingService", "CallRoute"]
