"""Application tests for ADR-029: custom endpoints, cascading per-role routing, hosted AUP gate, and ContentSafetyPort."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from backend.adapters.ai_routing_store import InMemoryAiRoutingStore
from backend.adapters.content_safety import HttpModerationContentSafety, NoopContentSafety
from backend.core.config import Settings
from backend.domain.ai_routing import ModelRole, ReasoningEffort
from backend.domain.content_safety import (
    AupAcceptanceRequiredError,
    ContentSafetyBlockedError,
    SafetySurface,
)
from backend.domain.credentials import Credential, CredentialProvider, CredentialStatus
from backend.domain.errors import CapabilityUnavailableError, ValidationError
from backend.domain.identity import AccessScope, AuthMode
from backend.domain.providers import (
    ProviderSpec,
    StructuredMode,
    request_model,
    request_provider_spec,
    request_reasoning_effort,
)
from backend.services.ai_routing_service import AiRoutingService
from backend.services.credential_service import ProviderRoute
from backend.services.provider_route import resolve_provider
from backend.services.send_preview import SendPreviewService

pytestmark = pytest.mark.application


class _FakeTenancy:
    def __init__(self) -> None:
        self.audits: list[tuple[str, dict[str, Any]]] = []

    async def require_permission(self, *args: Any, **kwargs: Any) -> None:
        return None

    async def require_project(self, *args: Any, **kwargs: Any) -> None:
        return None

    async def record_workspace_audit(
        self, scope: Any, *, workspace_id: str, action: str, detail: dict[str, Any], **kwargs: Any
    ) -> None:
        del scope, workspace_id, kwargs
        self.audits.append((action, detail))


class _FakeCredentials:
    def __init__(self, *, active_providers: dict[str, str] | None = None) -> None:
        self._active = active_providers or {}
        self.ai_routing: Any = None
        self.default_provider: str | None = next(iter(self._active), None)
        self.default_model: str | None = "anthropic/claude-sonnet-5.5"

    def attach_ai_routing(self, routing: Any) -> None:
        self.ai_routing = routing

    async def _active_by_provider(self, workspace_id: str) -> dict[str, Credential]:
        return {
            prov: Credential(
                id=f"cred_{prov}",
                workspace_id=workspace_id,
                owner_user_id="u1",
                provider=CredentialProvider(prov),
                label=prov,
                key_fingerprint="fp",
                key_last4="1234",
                key_version=1,
                status=CredentialStatus.ACTIVE,
            )
            for prov in self._active
        }

    async def resolve_for_use(self, scope: AccessScope, workspace_id: str, cred_id: str) -> str:
        del scope, workspace_id
        prov = cred_id.removeprefix("cred_")
        return self._active[prov]

    async def ai_choice(self, scope: AccessScope, workspace_id: str) -> Any:
        del scope, workspace_id
        from backend.services.credential_service import AiChoice

        return AiChoice(provider=self.default_provider, model=self.default_model, chosen=True)

    async def resolve_route_for_use(
        self, scope: AccessScope, workspace_id: str
    ) -> ProviderRoute | None:
        del scope, workspace_id
        if not self.default_provider:
            return None
        return ProviderRoute(
            credential_id=f"cred_{self.default_provider}",
            api_key=self._active[self.default_provider],
            provider=ProviderSpec(
                id=self.default_provider,
                label="OpenRouter",
                base_url="https://openrouter.ai/api/v1",
                structured=StructuredMode.SCHEMA,
                key_url="",
                default_model=self.default_model,
            ),
            model=self.default_model or "",
        )


class _FakeUsage:
    async def ensure_within_limits(self, **kwargs: Any) -> None:
        return None

    async def record(self, record: Any) -> None:
        return None


def _hosted_settings(**overrides: Any) -> Settings:
    base = {
        "AUTH_MODE": "hosted",
        "OIDC_ISSUER": "https://auth.example.com/o/novel",
        "OIDC_CLIENT_ID": "cid",
        "OIDC_CLIENT_SECRET": "csec",
        "OIDC_REDIRECT_URI": "https://novel.example.com/callback",
    }
    base.update(overrides)
    return Settings(**base)


def _hosted_scope(project_id: str = "proj_1") -> AccessScope:
    return AccessScope(
        auth_mode=AuthMode.HOSTED,
        actor_user_id="user_1",
        workspace_id="ws_1",
        project_id=project_id,
    )


def _local_scope(project_id: str = "proj_1") -> AccessScope:
    return AccessScope(
        auth_mode=AuthMode.LOCAL,
        actor_user_id="local-user",
        workspace_id="local-workspace",
        project_id=project_id,
    )


@pytest.mark.asyncio
async def test_custom_endpoints_enforce_ssrf_in_hosted_mode_and_allow_local_in_self_hosted() -> (
    None
):
    hosted_svc = AiRoutingService(
        InMemoryAiRoutingStore(),
        settings=_hosted_settings(),
        tenancy=_FakeTenancy(),
        credentials=_FakeCredentials(),
    )
    scope = _hosted_scope()
    for bad_url in (
        "http://api.example.com/v1",
        "https://127.0.0.1:8000/v1",
        "https://169.254.169.254/latest",
        "https://10.0.0.5/v1",
        "https://metadata.google.internal/v1",
    ):
        with pytest.raises(ValidationError):
            await hosted_svc.create_endpoint(scope, "ws_1", label="Bad", base_url=bad_url)

    local_svc = AiRoutingService(
        InMemoryAiRoutingStore(),
        settings=Settings(AUTH_MODE="local"),
        tenancy=_FakeTenancy(),
        credentials=_FakeCredentials(),
    )
    created = await local_svc.create_endpoint(
        _local_scope(),
        "local-workspace",
        label="Local vLLM",
        base_url="http://127.0.0.1:8000/v1/",
        structured_mode="prompted",
        supports_images=True,
        api_key=None,
    )
    assert created.base_url == "http://127.0.0.1:8000/v1"
    assert created.has_api_key is False
    assert created.supports_images is True
    assert created.structured_mode == "prompted"


@pytest.mark.asyncio
async def test_cascading_role_routing_mixes_builtin_and_custom_endpoints_and_project_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "backend.core.ssrf._default_resolver",
        lambda host, _port: ["93.184.216.34"] if host == "api.featherless.example" else [],
    )
    store = InMemoryAiRoutingStore()
    creds = _FakeCredentials(active_providers={"openrouter": "sk-or-key"})
    settings = _hosted_settings()
    svc = AiRoutingService(store, settings=settings, tenancy=_FakeTenancy(), credentials=creds)
    creds.attach_ai_routing(svc)
    scope_main = _hosted_scope(project_id="proj_main")
    scope_dark = _hosted_scope(project_id="proj_dark")

    # Add a custom ZDR endpoint (using an IP-free public hostname resolved via monkeypatch).
    custom_ep = await store.create_endpoint(
        workspace_id="ws_1",
        endpoint_id="ep_zdr",
        label="Featherless ZDR",
        base_url="https://api.featherless.example/v1",
        structured_mode="prompted",
        supports_images=True,
        supports_streaming=True,
        api_key="sk-zdr-secret",
        actor_user_id="user_1",
    )

    # Workspace-wide: check -> custom ZDR DeepSeek V4.1 Flash at low reasoning effort.
    await svc.set_workspace_role_route(
        scope_main,
        "ws_1",
        role=ModelRole.CHECK,
        provider=custom_ep.provider_id,
        model="deepseek-v4.1-flash-1214-abliterated",
        reasoning_effort=ReasoningEffort.LOW,
    )
    # Project-specific: proj_dark overrides draft -> custom ZDR endpoint.
    await svc.set_project_role_route(
        scope_dark,
        "ws_1",
        "proj_dark",
        role=ModelRole.DRAFT,
        provider=custom_ep.provider_id,
        model="kimi-k3.1-pro",
        reasoning_effort=ReasoningEffort.NONE,
    )

    # 1. proj_main DRAFT falls back to workspace default (OpenRouter).
    _, key, url, _ = await resolve_provider(
        settings=settings, credentials=creds, usage=_FakeUsage(), scope=scope_main, role="draft"
    )
    assert key == "sk-or-key"
    assert url == "https://openrouter.ai/api/v1"
    assert request_model() == "anthropic/claude-sonnet-5.5"
    assert request_reasoning_effort() is None
    assert request_provider_spec() is None

    # 2. proj_main CHECK uses workspace override (custom ZDR endpoint + low effort).
    _, key, url, _ = await resolve_provider(
        settings=settings, credentials=creds, usage=_FakeUsage(), scope=scope_main, role="check"
    )
    assert key == "sk-zdr-secret"
    assert url == "https://api.featherless.example/v1"
    assert request_model() == "deepseek-v4.1-flash-1214-abliterated"
    assert request_reasoning_effort() == "low"
    custom_spec = request_provider_spec()
    assert custom_spec is not None
    assert custom_spec.structured is StructuredMode.PROMPTED

    # 3. proj_dark DRAFT uses project override (beats workspace default).
    _, key, url, _ = await resolve_provider(
        settings=settings, credentials=creds, usage=_FakeUsage(), scope=scope_dark, role="draft"
    )
    assert key == "sk-zdr-secret"
    assert request_model() == "kimi-k3.1-pro"
    assert request_reasoning_effort() == "none"

    # 4. SendPreviewService reflects the resolved role route without exposing any secret.
    preview_svc = SendPreviewService(settings=settings, credentials=creds)
    route_dark_draft = await preview_svc.route(
        scope_dark, "ws_1", role="draft", project_id="proj_dark"
    )
    assert route_dark_draft is not None
    assert route_dark_draft.label == "Featherless ZDR"
    assert route_dark_draft.model == "kimi-k3.1-pro"
    assert route_dark_draft.role == "draft"
    assert route_dark_draft.reasoning_effort == "none"

    # 5. Deleting the custom endpoint cleans up routes pointing to it.
    await svc.delete_endpoint(scope_main, "ws_1", custom_ep.id)
    ws_overrides, _ = await svc.list_workspace_role_routes(scope_main, "ws_1")
    proj_overrides, _ = await svc.list_project_role_routes(scope_dark, "ws_1", "proj_dark")
    assert ws_overrides == []
    assert proj_overrides == []


@pytest.mark.asyncio
async def test_hosted_aup_gate_blocks_until_accepted_and_rechecks_on_version_bump() -> None:
    store = InMemoryAiRoutingStore()
    creds = _FakeCredentials(active_providers={"openrouter": "sk-or-key"})
    settings_v1 = _hosted_settings(HOSTED_AUP_REQUIRED=True, HOSTED_AUP_VERSION="2026-12-19")
    svc_v1 = AiRoutingService(
        store, settings=settings_v1, tenancy=_FakeTenancy(), credentials=creds
    )
    creds.attach_ai_routing(svc_v1)
    scope = _hosted_scope()

    status = await svc_v1.aup_status(scope)
    assert status.required is True
    assert status.accepted is False

    with pytest.raises(AupAcceptanceRequiredError) as exc_info:
        await resolve_provider(
            settings=settings_v1, credentials=creds, usage=_FakeUsage(), scope=scope, role="draft"
        )
    assert exc_info.value.status_code == 403
    assert exc_info.value.code == "aup_acceptance_required"

    accepted = await svc_v1.accept_aup(scope)
    assert accepted.accepted is True
    assert accepted.accepted_at is not None

    # After acceptance, AI calls proceed normally.
    _, key, _, _ = await resolve_provider(
        settings=settings_v1, credentials=creds, usage=_FakeUsage(), scope=scope, role="draft"
    )
    assert key == "sk-or-key"

    # Bumping HOSTED_AUP_VERSION requires re-confirmation.
    settings_v2 = _hosted_settings(HOSTED_AUP_REQUIRED=True, HOSTED_AUP_VERSION="2027-01-01")
    svc_v2 = AiRoutingService(
        store, settings=settings_v2, tenancy=_FakeTenancy(), credentials=creds
    )
    with pytest.raises(AupAcceptanceRequiredError):
        await svc_v2.ensure_aup_accepted(scope)

    # Local mode never enforces the hosted AUP gate even if the flag is set.
    local_svc = AiRoutingService(
        store,
        settings=Settings(AUTH_MODE="local", HOSTED_AUP_REQUIRED=True),
        tenancy=_FakeTenancy(),
        credentials=creds,
    )
    local_status = await local_svc.aup_status(_local_scope())
    assert local_status.required is False
    await local_svc.ensure_aup_accepted(_local_scope())


@pytest.mark.asyncio
async def test_http_moderation_allows_consensual_adult_fiction_and_blocks_hard_red_lines() -> None:
    def _transport(response_body: dict[str, Any] | None = None, *, status: int = 200) -> Any:
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path.endswith("/moderations")
            if status >= 500:
                return httpx.Response(status, text="upstream down")
            return httpx.Response(status, content=json.dumps(response_body or {}))

        return httpx.MockTransport(handler)

    # Consensual adult erotica ("sexual": True) is explicitly ALLOWED.
    adult_ok = HttpModerationContentSafety(
        base_url="https://mod.example.com/v1",
        api_key="sk-mod",
        transport=_transport(
            {"results": [{"flagged": True, "categories": {"sexual": True, "sexual/minors": False}}]}
        ),
    )
    verdict = await adult_ok.check_text(
        "Consensual adult scene.", surface=SafetySurface.AI_PROMPT.value
    )
    assert verdict.allowed is True

    # Hard red-line category ("sexual/minors": True) is BLOCKED with HTTP 422.
    hard_block = HttpModerationContentSafety(
        base_url="https://mod.example.com/v1",
        api_key="sk-mod",
        transport=_transport(
            {"results": [{"flagged": True, "categories": {"sexual/minors": True}}]}
        ),
    )
    with pytest.raises(ContentSafetyBlockedError) as blocked:
        await hard_block.check_text("bad content", surface=SafetySurface.AI_PROMPT.value)
    assert blocked.value.status_code == 422
    assert blocked.value.extensions["categories"] == ["sexual/minors"]

    # Fail-closed returns HTTP 503 when moderation endpoint is unreachable.
    fail_closed = HttpModerationContentSafety(
        base_url="https://mod.example.com/v1",
        fail_mode="closed",
        media_fail_mode="closed",
        transport=_transport(status=503),
    )
    with pytest.raises(CapabilityUnavailableError):
        await fail_closed.check_image(
            b"\x89PNG\r\n\x1a\n",
            content_type="image/png",
            surface=SafetySurface.MEDIA_UPLOAD.value,
        )

    # Fail-open allows with reason='fail_open' when explicitly configured.
    fail_open = HttpModerationContentSafety(
        base_url="https://mod.example.com/v1",
        fail_mode="open",
        transport=_transport(status=503),
    )
    open_verdict = await fail_open.check_text("text", surface=SafetySurface.AI_PROMPT.value)
    assert open_verdict.allowed is True
    assert open_verdict.reason == "fail_open"

    # NoopContentSafety is disabled and always allows.
    noop = NoopContentSafety()
    assert noop.enabled is False
    assert (
        await noop.check_text("anything", surface=SafetySurface.AI_PROMPT.value)
    ).allowed is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [{}, {"results": []}, {"results": [{}]}, {"results": [{"categories": {"sexual": "false"}}]}],
)
async def test_malformed_moderation_result_uses_configured_failure_mode(payload):
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
    closed = HttpModerationContentSafety(base_url="https://guard.test", transport=transport)
    with pytest.raises(CapabilityUnavailableError):
        await closed.check_text("story", surface="ai_prompt")
    opened = HttpModerationContentSafety(
        base_url="https://guard.test", transport=transport, media_fail_mode="open"
    )
    verdict = await opened.check_image(b"image", content_type="image/png", surface="media_upload")
    assert verdict.reason == "fail_open"


@pytest.mark.asyncio
async def test_local_preview_reflects_configured_server_and_connected_computer():
    from backend.domain.connector import MY_COMPUTER

    settings = Settings(
        AUTH_MODE="local",
        AI_PROVIDER="openai",
        AI_BASE_URL="http://127.0.0.1:8081/v1",
        AI_MODEL_DRAFT="writer",
    )
    creds = _FakeCredentials()
    routing = AiRoutingService(
        InMemoryAiRoutingStore(), settings=settings, tenancy=_FakeTenancy(), credentials=creds
    )
    creds.attach_ai_routing(routing)
    previews = SendPreviewService(settings=settings, credentials=creds)
    scope = _local_scope()
    route = await previews.route(scope, "local-workspace", role="draft")
    assert route.base_url == settings.AI_BASE_URL
    assert route.model == "writer"
    creds.default_provider = MY_COMPUTER
    creds.default_model = "my-device"
    device = await previews.route(scope, "local-workspace", role="draft")
    assert device.provider == MY_COMPUTER and device.model == "my-device"
    _, resolved = await routing.list_workspace_role_routes(scope, "local-workspace")
    assert all(item.provider == MY_COMPUTER for item in resolved)


@pytest.mark.asyncio
async def test_custom_route_on_server_url_uses_its_own_flags_and_restores_spec():
    from backend.adapters.ai import OpenAIGateway

    url = "http://127.0.0.1:8081/v1"
    settings = Settings(AUTH_MODE="local", AI_BASE_URL=url)
    creds = _FakeCredentials()
    routing = AiRoutingService(
        InMemoryAiRoutingStore(), settings=settings, tenancy=_FakeTenancy(), credentials=creds
    )
    creds.attach_ai_routing(routing)
    scope = _local_scope()
    ep = await routing.create_endpoint(
        scope,
        "local-workspace",
        label="shared",
        base_url=url,
        supports_images=False,
        supports_streaming=False,
    )
    await routing.set_workspace_role_route(
        scope, "local-workspace", role=ModelRole.VISION, provider=ep.provider_id, model="custom"
    )
    gateway = OpenAIGateway(
        api_key="", default_model="default", base_url=url, image_input=True, streaming=True
    )
    previews = SendPreviewService(settings=settings, credentials=creds, ai=gateway)
    route = await previews.route(scope, "local-workspace", role="vision")
    before = request_provider_spec()
    caps = await previews.route_capabilities(route)
    assert not caps.supports_streaming and not caps.sees_images
    assert caps.provider == ep.provider_id
    assert request_provider_spec() is before
    assert gateway.capabilities().sees_images


@pytest.mark.asyncio
async def test_confirmation_tracks_custom_endpoint_path_even_on_same_host(monkeypatch):
    from backend.adapters.ai import OpenAIGateway
    from backend.domain.context_parts import ContextChoice, ImagePart
    from backend.domain.usage_controls import NeedsConfirmation
    from backend.services.send_preview import agreed_sending, ask_again_before_sending

    monkeypatch.setattr("backend.core.ssrf._default_resolver", lambda host, port: ["93.184.216.34"])
    settings = _hosted_settings()
    creds = _FakeCredentials(active_providers={"openrouter": "sk-or-key"})
    routing = AiRoutingService(
        InMemoryAiRoutingStore(), settings=settings, tenancy=_FakeTenancy(), credentials=creds
    )
    creds.attach_ai_routing(routing)
    scope = _hosted_scope(project_id="proj_main")
    endpoint = await routing.create_endpoint(
        scope, "ws_1", label="Gateway", supports_images=True, base_url="https://gateway.example/one"
    )
    await routing.set_workspace_role_route(
        scope, "ws_1", role=ModelRole.DRAFT, provider=endpoint.provider_id, model="custom"
    )
    gateway = OpenAIGateway(api_key="", default_model="default", image_input=True)
    service = SendPreviewService(settings=settings, credentials=creds, ai=gateway)
    image = ImagePart(
        key="picture",
        asset_id="a",
        version_id="v",
        content_type="image/png",
        byte_length=100,
        checksum="c",
        label="Portrait",
        choice=ContextChoice.SEND,
    )

    async def preview():
        return await service.preview(
            scope, "ws_1", words=100, estimated_tokens=150, media=[image], role="draft"
        )

    first = await preview()
    assert first.asks_first
    payload = {"confirmed_sending": agreed_sending(first)}
    ask_again_before_sending(payload, first, doing="Drafting")
    await routing.update_endpoint(
        scope,
        "ws_1",
        endpoint.id,
        label="Gateway",
        supports_images=True,
        base_url="https://gateway.example/two",
    )
    second = await preview()
    assert first.destination == second.destination == "gateway.example"
    assert first.route_digest != second.route_digest
    assert first.digest != second.digest
    with pytest.raises(NeedsConfirmation):
        ask_again_before_sending(payload, second, doing="Drafting")
