"""Regression tests for cleanup, security, storage, GPU, and context hardening fixes."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.routing import APIRoute
from pydantic import BaseModel

from backend.adapters.ai_routing_store import InMemoryAiRoutingStore
from backend.adapters.gpu_store import _SecretBox
from backend.api import mcp_tools
from backend.api.auth import (
    require_csrf,
    require_project_scope,
    require_workspace_scope,
)
from backend.core.config import Settings
from backend.core.crypto import (
    CryptoError,
    decrypt_object_stream,
    encrypt_object_stream,
    generate_dek,
    generate_kek,
)
from backend.domain.ai_routing import ModelRole, ReasoningEffort, ThinkStreamFilter
from backend.domain.check_passes import CheckPass, pass_material
from backend.domain.context import (
    SCENE_DRAFT_POLICY,
    ContextItem,
    ContextSection,
    LeftOut,
    assemble,
    diversify,
)
from backend.domain.errors import CapabilityUnavailableError, ValidationError
from backend.domain.identity import AccessScope, AuthMode
from backend.domain.worldtime import At, Between
from backend.services.agent_runtime import _compact_messages
from backend.services.agent_tools import AgentToolContext, _wrap_mcp_tool
from backend.services.ai_routing_service import AiRoutingService
from backend.services.visual_context import fact_active_at
from gpu_service.app import _is_safe_callback_url
from gpu_service.crypto_transfer import TenantLoraCache, TransferCryptoError
from gpu_service.queue import VramJobQueue
from gpu_service.workflows import WorkflowParams, build_workflow

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# 1. ThinkStreamFilter split-chunk newline handling
# ---------------------------------------------------------------------------


def test_think_stream_filter_strips_leading_newlines_split_across_chunks() -> None:
    filt = ThinkStreamFilter()
    out = []
    for chunk in ("<think>plan step 1", "</think>", "\n", "\nHello", " world."):
        out.append(filt.feed(chunk))
    out.append(filt.flush())
    assert "".join(out) == "Hello world."


# ---------------------------------------------------------------------------
# 2. Context spotlight secrecy & origin_section preservation for check passes
# ---------------------------------------------------------------------------


def test_spotlight_never_unexcludes_secret_when_secrets_disabled() -> None:
    secret = ContextItem(
        key="secret:f1",
        section=ContextSection.SECRETS,
        text="Mara is secretly the heir.",
        reason="Secret not known to viewpoint character.",
        authority="fact",
        record_type="fact",
        record_id="f1",
        score=50.0,
    )
    ctx = assemble(
        [secret],
        policy=SCENE_DRAFT_POLICY,
        spotlights=("secret:f1",),
        include_secrets=False,
    )
    assert all(item.key != "secret:f1" for item in ctx.items)
    assert any(out.item.key == "secret:f1" and out.reason is LeftOut.SECRET for out in ctx.left_out)


def test_spotlighted_items_preserve_origin_section_for_check_passes() -> None:
    picture = ContextItem(
        key="picture:ast_1",
        section=ContextSection.PICTURES,
        text="A brass lantern with a cracked lens.",
        reason="Linked to scene.",
        authority="picture",
        record_type="asset",
        record_id="ast_1",
        score=40.0,
    )
    cast = ContextItem(
        key="cast:char_1",
        section=ContextSection.CAST,
        text="Mara has a crescent scar on her left palm.",
        reason="Present in scene.",
        authority="entry",
        record_type="entity",
        record_id="char_1",
        score=60.0,
    )
    ctx = assemble(
        [picture, cast],
        policy=SCENE_DRAFT_POLICY,
        spotlights=("picture:ast_1", "cast:char_1"),
    )
    by_key = {item.key: item for item in ctx.items}
    assert by_key["picture:ast_1"].section is ContextSection.SPOTLIGHT
    assert by_key["picture:ast_1"].origin_section is ContextSection.PICTURES
    assert by_key["cast:char_1"].section is ContextSection.SPOTLIGHT
    assert by_key["cast:char_1"].origin_section is ContextSection.CAST

    pic_material = pass_material(CheckPass.PICTURES, ctx)
    assert "brass lantern" in pic_material.story
    continuity_material = pass_material(CheckPass.CONTINUITY, ctx)
    assert "crescent scar" in continuity_material.story


# ---------------------------------------------------------------------------
# 3. Incremental O(N^2) diversify() demotes near-duplicates
# ---------------------------------------------------------------------------


def test_diversify_demotes_near_duplicate_passages() -> None:
    a = ContextItem(
        key="p1",
        section=ContextSection.WRITING,
        text="Lantern harbor fog rolled past the rusted iron gate at midnight.",
        reason="Passage 1",
        authority="writing",
        record_type="source_text",
        record_id="t1",
        score=50.0,
    )
    a_dup = ContextItem(
        key="p2",
        section=ContextSection.WRITING,
        text="Lantern harbor fog rolled past the rusted iron gate at midnight!",
        reason="Passage 2",
        authority="writing",
        record_type="source_text",
        record_id="t2",
        score=49.0,
    )
    b = ContextItem(
        key="p3",
        section=ContextSection.WRITING,
        text="Inside the mountain observatory, astronomers charted eclipses on copper plates.",
        reason="Passage 3",
        authority="writing",
        record_type="source_text",
        record_id="t3",
        score=45.0,
    )
    ranked = diversify([a, a_dup, b])
    assert [item.key for item in ranked] == ["p1", "p3", "p2"]
    assert any(sig.name == "diversity" and sig.effect < 0 for sig in ranked[2].signals)


# ---------------------------------------------------------------------------
# 4. Chunked stream decryption across exact multiples & truncation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("size", [0, 512, 1024, 1536, 2048])
def test_decrypt_object_stream_exact_chunk_multiples(size: int) -> None:
    dek = generate_dek()
    payload = bytes(range(256)) * (size // 256) + b"x" * (size % 256)
    encrypted = b"".join(
        encrypt_object_stream(
            [payload],
            dek=dek,
            workspace_id="ws_1",
            project_id="prj_1",
            object_key="exact.bin",
            chunk_size=512,
        )
    )
    recovered = b"".join(
        decrypt_object_stream(
            [encrypted[i : i + 97] for i in range(0, len(encrypted), 97)],
            dek=dek,
            workspace_id="ws_1",
            project_id="prj_1",
            object_key="exact.bin",
        )
    )
    assert recovered == payload

    if size > 0:
        with pytest.raises(CryptoError):
            b"".join(
                decrypt_object_stream(
                    [encrypted[:-10]],
                    dek=dek,
                    workspace_id="ws_1",
                    project_id="prj_1",
                    object_key="exact.bin",
                )
            )


# ---------------------------------------------------------------------------
# 5. Agent compaction preserves tool_calls / tool message pairs
# ---------------------------------------------------------------------------


def test_compact_messages_never_orphans_tool_results() -> None:
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": "System prompt."},
        {"role": "user", "content": "Initial task."},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "search", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": "x" * 1500},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_2",
                    "type": "function",
                    "function": {"name": "read", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_2", "content": "y" * 1500},
        {"role": "assistant", "content": "Summary so far."},
        {"role": "user", "content": "Continue."},
    ]
    # keep_tail=3 would naively slice right before the tool message for call_2!
    compacted = _compact_messages(messages, summary_lines=["Searched facts."], keep_tail=3)
    # Recap must use "user" role (never a mid-conversation "system" message).
    assert [m["role"] for m in compacted[:3]] == ["system", "user", "user"]
    # No kept message may be a tool message whose preceding assistant(tool_calls) was dropped.
    seen_call_ids: set[str] = set()
    for msg in compacted:
        assert msg["role"] in ("system", "user", "assistant", "tool")
        if msg["role"] == "assistant":
            for call in msg.get("tool_calls") or []:
                seen_call_ids.add(call["id"])
        if msg["role"] == "tool":
            assert msg["tool_call_id"] in seen_call_ids


# ---------------------------------------------------------------------------
# 6. What-If sandbox tool wrapper pins branch_id against model override
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_what_if_sandbox_tool_cannot_override_branch() -> None:
    captured: dict[str, Any] = {}

    class _Args(BaseModel):
        story: str = ""
        what_if: str | None = None

    async def _run(call: mcp_tools.ToolCall) -> dict[str, Any]:
        captured["what_if"] = call.arguments.what_if  # type: ignore[attr-defined]
        captured["story"] = call.arguments.story  # type: ignore[attr-defined]
        return {"ok": True}

    raw_tool = mcp_tools.Tool(
        name="fake_branch_tool",
        title="Fake branch tool",
        description="Test tool",
        arguments=_Args,
        run=_run,
        writes=True,
    )
    wrapped = _wrap_mcp_tool(raw_tool)
    ctx = AgentToolContext(
        scope=AccessScope(
            actor_user_id="user_1",
            auth_mode=AuthMode.LOCAL,
            workspace_id="local-workspace",
            project_id="prj_1",
        ),
        container=object(),
        branch_id="br_sandbox_123",
        allow_writes=True,
    )
    # Model tries to target main branch or another branch — wrapper must force sandbox branch.
    await wrapped.run(ctx, _Args(story="", what_if="br_main_escape"))
    assert captured == {"story": "prj_1", "what_if": "br_sandbox_123"}


# ---------------------------------------------------------------------------
# 7. Visual context temporal bounds support real Fact.starts/ends (At/Between)
# ---------------------------------------------------------------------------


def test_fact_active_at_reads_real_starts_and_ends_time_models() -> None:
    @dataclass
    class _Fact:
        starts: Any = None
        ends: Any = None

    f_at = _Fact(starts=At(at=10), ends=At(at=20))
    assert fact_active_at(f_at, 9) is False
    assert fact_active_at(f_at, 10) is True
    assert fact_active_at(f_at, 19) is True
    assert fact_active_at(f_at, 20) is False

    f_between = _Fact(starts=Between(earliest=5, latest=8), ends=Between(earliest=12, latest=15))
    assert fact_active_at(f_between, 4) is False
    assert fact_active_at(f_between, 5) is True
    assert fact_active_at(f_between, 14) is True
    assert fact_active_at(f_between, 15) is False


# ---------------------------------------------------------------------------
# 8. GPU SecretBox refuses empty KEK on non-empty secret
# ---------------------------------------------------------------------------


def test_gpu_secret_box_refuses_empty_kek_for_non_empty_secret() -> None:
    box = _SecretBox(kek="", key_version=1)
    assert box.seal("") == (1, "")
    with pytest.raises(CapabilityUnavailableError):
        box.seal("sk-gpu-secret")

    valid = _SecretBox(kek=generate_kek(), key_version=1)
    version, sealed = valid.seal("sk-gpu-secret")
    assert version == 1
    assert valid.unseal(sealed) == "sk-gpu-secret"
    assert _SecretBox(kek=generate_kek(), key_version=2).missing_version(sealed) == 1


# ---------------------------------------------------------------------------
# 9. gpu_service hardening: callback SSRF, tenant LoRA isolation, queue cancel/eviction, workflow wiring
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gpu_callback_ssrf_and_tenant_lora_cache_isolation(tmp_path: Any) -> None:
    assert await _is_safe_callback_url("http://example.com/hook", allow_private=False) is False
    assert await _is_safe_callback_url("https://127.0.0.1/hook", allow_private=False) is False
    assert (
        await _is_safe_callback_url("https://169.254.169.254/latest", allow_private=False) is False
    )
    assert (
        await _is_safe_callback_url("https://metadata.google.internal/hook", allow_private=True)
        is False
    )
    assert await _is_safe_callback_url("http://127.0.0.1:8000/hook", allow_private=True) is True

    cache = TenantLoraCache(tmp_path / "loras", max_bytes=1024)
    cache.put("ws_1", "sharedhash", b"tenant-one")
    cache.put("ws_2", "sharedhash", b"tenant-two")
    assert cache.get("ws_1", "sharedhash") is not None
    assert cache.get("ws_2", "sharedhash") is not None
    assert cache.get("ws_1", "sharedhash") != cache.get("ws_2", "sharedhash")
    assert cache.get("ws_1", "sharedhash").read_bytes() == b"tenant-one"  # type: ignore[union-attr]
    assert cache.get("ws_2", "sharedhash").read_bytes() == b"tenant-two"  # type: ignore[union-attr]

    with pytest.raises(TransferCryptoError):
        cache.put("ws_1", "../escape", b"bad")


@pytest.mark.asyncio
async def test_gpu_vram_queue_cancel_dedupes_and_evicts_finished() -> None:
    queue = VramJobQueue()
    queue.MAX_FINISHED_JOBS = 3
    gate = asyncio.Event()

    async def _slow_work(_job: Any, _report: Any) -> list[dict[str, Any]]:
        await gate.wait()
        return []

    async def _fast_work(_job: Any, _report: Any) -> list[dict[str, Any]]:
        return []

    first = queue.submit(kind="generate", workspace_id="ws_1", work=_slow_work)
    second = queue.submit(kind="generate", workspace_id="ws_1", work=_fast_work)
    await asyncio.sleep(0.02)
    assert first.status == "running"
    assert second.status == "queued"

    # Cancelling a queued job records a single cancelled status event.
    assert queue.cancel(second.job_id) is True
    gate.set()
    await asyncio.gather(first._task, second._task)  # type: ignore[arg-type]
    status_events = [e for e in second.events if e.get("event") == "status"]
    assert len(status_events) == 1

    # Submit additional fast jobs so finished eviction triggers.
    for _ in range(5):
        job = queue.submit(kind="generate", workspace_id="ws_1", work=_fast_work)
        assert job._task is not None
        await job._task
    assert len(queue._jobs) <= queue.MAX_FINISHED_JOBS


def test_gpu_workflow_wires_lora_clip_and_combines_multiple_slots() -> None:
    wf = build_workflow(
        WorkflowParams(
            theme_id="anime-manga",
            task="scene_compose",
            prompt="Two scouts on the dock",
            loras=[{"file": "aria.safetensors", "strength": 0.85}],
            composition_slots=[
                {"slot": "left", "prompt": "Aria on left", "region": [0.0, 0.0, 0.5, 1.0]},
                {"slot": "right", "prompt": "Tobin on right", "region": [0.5, 0.0, 0.5, 1.0]},
            ],
        )
    )
    # LoRA clip output (slot 1) feeds positive/negative CLIPTextEncode nodes.
    assert wf["2"]["inputs"]["clip"] == ["10", 1]
    assert wf["3"]["inputs"]["clip"] == ["10", 1]
    # Both regional slots are combined via ConditioningCombine into KSampler positive input.
    combine_nodes = [
        nid for nid, node in wf.items() if node.get("class_type") == "ConditioningCombine"
    ]
    assert len(combine_nodes) == 1
    assert wf["5"]["inputs"]["positive"] == [combine_nodes[-1], 0]


# ---------------------------------------------------------------------------
# 10. Custom endpoint DNS rebinding blocked at call resolution time
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_custom_endpoint_dns_rebinding_blocked_at_call_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolved_ip = ["93.184.216.34"]
    monkeypatch.setattr(
        "backend.core.ssrf._default_resolver",
        lambda _host, _port: list(resolved_ip),
    )
    store = InMemoryAiRoutingStore()
    settings = Settings(
        AUTH_MODE="hosted",
        OIDC_ISSUER="https://id.example.test",
        OIDC_CLIENT_ID="novel",
        OIDC_CLIENT_SECRET="secret",
        OIDC_REDIRECT_URI="https://app.example.test/auth/callback",
        SESSION_SECRET="s" * 32,
        CREDENTIAL_MASTER_KEY="k" * 32,
    )

    class _AllowTenancy:
        async def require_permission(self, *_args: Any, **_kwargs: Any) -> None:
            return None

        async def record_workspace_audit(self, *_args: Any, **_kwargs: Any) -> None:
            return None

    svc = AiRoutingService(store, settings=settings, tenancy=_AllowTenancy(), credentials=None)
    scope = AccessScope(
        actor_user_id="user_1",
        auth_mode=AuthMode.HOSTED,
        workspace_id="ws_1",
        project_id="prj_1",
    )
    ep = await svc.create_endpoint(
        scope,
        "ws_1",
        label="Rebinding host",
        base_url="https://api.rebind.example/v1",
        api_key="sk-test",
    )
    await svc.set_workspace_role_route(
        scope,
        "ws_1",
        role=ModelRole.DRAFT,
        provider=ep.provider_id,
        model="test-model",
        reasoning_effort=ReasoningEffort.DEFAULT,
    )

    # DNS initially resolves to public IP -> succeeds.
    route = await svc.resolve_for_call(scope, role=ModelRole.DRAFT)
    assert route is not None and route.base_url == "https://api.rebind.example/v1"

    # DNS rebinds to loopback -> blocked at call time.
    resolved_ip[0] = "127.0.0.1"
    with pytest.raises(ValidationError):
        await svc.resolve_for_call(scope, role=ModelRole.DRAFT)


# ---------------------------------------------------------------------------
# 11. No GET endpoint under /api/v1/ may require CSRF / write scope dependencies
# ---------------------------------------------------------------------------


def _collect_dep_callables(dependant: Any) -> set[Any]:
    found: set[Any] = set()
    if dependant is None:
        return found
    if getattr(dependant, "call", None) is not None:
        found.add(dependant.call)
    for sub in getattr(dependant, "dependencies", ()) or ():
        found.update(_collect_dep_callables(sub))
    return found


def test_no_api_v1_get_route_requires_csrf_scope() -> None:
    from backend.main import create_app

    app = create_app(Settings(AUTH_MODE="local"))
    offenders: list[str] = []
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        if not route.path.startswith("/api/v1/"):
            continue
        if "GET" not in (route.methods or set()):
            continue
        deps = _collect_dep_callables(route.dependant)
        if require_csrf in deps or require_project_scope in deps or require_workspace_scope in deps:
            offenders.append(route.path)
    assert offenders == [], f"GET routes must not require CSRF write scopes: {offenders}"
