"""Unit tests for two-tier GPU routing, custom workflow gating, quotas, and SSRF (ADR-028)."""

from __future__ import annotations

import asyncio

import pytest

from backend.adapters.gpu_http import sign_webhook_payload, verify_webhook_signature
from backend.adapters.gpu_store import InMemoryGpuStore
from backend.domain.errors import ForbiddenError, RateLimitedError, ValidationError
from backend.services.gpu_routing import GpuRoutingService

pytestmark = pytest.mark.unit


def test_workspace_gpu_overrides_site_and_enforces_custom_workflow_rules() -> None:
    async def _run() -> None:
        store = InMemoryGpuStore()
        routing = GpuRoutingService(
            store=store,
            hosted_mode=True,
            resolver=lambda host, _port: ["93.184.216.34"],
        )
        await routing.save_site_setup(
            base_url="https://site-gpu.example.org",
            enabled=True,
            daily_image_quota=2,
            daily_lora_quota=1,
            bearer_token="site_tok_1234",
            webhook_secret="wh_sec_5678",
        )
        # Site GPU allows curated workflows up to quota, refuses custom workflows with 403.
        ep1 = await routing.resolve("ws_1", reserve_images=2)
        assert ep1.tier == "site"
        with pytest.raises(RateLimitedError):
            await routing.resolve("ws_1", reserve_images=1)
        with pytest.raises(ForbiddenError):
            await routing.resolve("ws_1", custom_workflow=True)

        # Workspace BYO GPU takes precedence and bypasses site quota.
        await routing.save_workspace_endpoint(
            "ws_1",
            base_url="https://byo-gpu.example.org",
            enabled=True,
            allow_custom_workflows=True,
            bearer_token="byo_tok_9999",
        )
        ep2 = await routing.resolve("ws_1", custom_workflow=True, reserve_images=10)
        assert ep2.tier == "workspace"
        assert ep2.allow_custom_workflows is True

        # Workspace purge clears BYO endpoint and quota usage.
        deleted = await store.delete_workspace("ws_1")
        assert deleted >= 2

    asyncio.run(_run())


def test_hosted_mode_blocks_private_byo_gpu_url_and_verifies_hmac() -> None:
    routing = GpuRoutingService(
        store=InMemoryGpuStore(),
        hosted_mode=True,
        resolver=lambda host, _port: ["127.0.0.1"],
    )
    with pytest.raises(ValidationError):
        asyncio.run(
            routing.save_workspace_endpoint(
                "ws_1",
                base_url="https://localhost/gpu",
                enabled=True,
                allow_custom_workflows=False,
            )
        )
    body = b'{"job_id":"j1","status":"succeeded"}'
    sig = sign_webhook_payload("top-secret", body)
    assert verify_webhook_signature("top-secret", body, sig) is True
    assert verify_webhook_signature("top-secret", body, "bad-sig") is False


def test_site_quota_reservation_is_atomic_under_concurrent_requests() -> None:
    async def _run() -> None:
        store = InMemoryGpuStore()
        routing = GpuRoutingService(
            store=store,
            hosted_mode=True,
            resolver=lambda host, _port: ["93.184.216.34"],
        )
        await routing.save_site_setup(
            base_url="https://site-gpu.example.org",
            enabled=True,
            daily_image_quota=2,
            daily_lora_quota=1,
            bearer_token="site_tok_1234",
            webhook_secret="wh_sec_5678",
        )
        results = await asyncio.gather(
            *(routing.resolve("ws_1", reserve_images=1) for _ in range(5)),
            return_exceptions=True,
        )
        succeeded = [r for r in results if not isinstance(r, BaseException)]
        rejected = [r for r in results if isinstance(r, RateLimitedError)]
        assert len(succeeded) == 2
        assert len(rejected) == 3

        lora_results = await asyncio.gather(
            *(routing.resolve("ws_1", reserve_loras=1) for _ in range(3)),
            return_exceptions=True,
        )
        assert len([r for r in lora_results if not isinstance(r, BaseException)]) == 1
        assert len([r for r in lora_results if isinstance(r, RateLimitedError)]) == 2

    asyncio.run(_run())
