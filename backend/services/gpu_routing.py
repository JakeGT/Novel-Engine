"""Two-tier GPU routing, SSRF validation, custom-workflow gating, and daily quotas (ADR-028)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from backend.adapters.gpu_store import today_utc
from backend.core.ssrf import UnsafeOutboundURLError, validate_outbound_url
from backend.domain.errors import (
    CapabilityUnavailableError,
    ForbiddenError,
    RateLimitedError,
    ValidationError,
)
from backend.domain.visuals import GpuEndpointConfig


class GpuRoutingService:
    """Resolve workspace BYO GPU vs. optional quota-capped site GPU."""

    def __init__(
        self,
        *,
        store: Any,
        hosted_mode: bool = False,
        allow_private_local: bool = True,
        resolver: Callable[[str, int], list[str]] | None = None,
    ) -> None:
        self._store = store
        self._hosted_mode = hosted_mode
        self._allow_private_local = allow_private_local
        self._resolver = resolver

    def validate_endpoint_url(self, url: str) -> str:
        cleaned = (url or "").strip()
        if not cleaned:
            raise ValidationError("Enter the GPU server address.")
        try:
            return validate_outbound_url(
                cleaned,
                allow_http=not self._hosted_mode,
                allow_private=(not self._hosted_mode and self._allow_private_local),
                resolver=self._resolver,
            )
        except UnsafeOutboundURLError as error:
            raise ValidationError(str(error)) from error

    async def save_site_setup(
        self,
        *,
        base_url: str,
        enabled: bool,
        daily_image_quota: int,
        daily_lora_quota: int,
        bearer_token: str | None = None,
        webhook_secret: str | None = None,
        updated_by: str | None = None,
    ) -> dict[str, Any]:
        url = (
            await asyncio.to_thread(self.validate_endpoint_url, base_url)
            if (enabled or base_url.strip())
            else ""
        )
        if daily_image_quota < 0 or daily_lora_quota < 0:
            raise ValidationError("Daily quotas cannot be negative.")
        result: dict[str, Any] = await self._store.save_site_setup(
            base_url=url,
            enabled=enabled,
            daily_image_quota=daily_image_quota,
            daily_lora_quota=daily_lora_quota,
            bearer_token=bearer_token,
            webhook_secret=webhook_secret,
            updated_by=updated_by,
        )
        return result

    async def save_workspace_endpoint(
        self,
        workspace_id: str,
        *,
        base_url: str,
        enabled: bool,
        allow_custom_workflows: bool,
        bearer_token: str | None = None,
        webhook_secret: str | None = None,
    ) -> dict[str, Any]:
        url = (
            await asyncio.to_thread(self.validate_endpoint_url, base_url)
            if (enabled or base_url.strip())
            else ""
        )
        result: dict[str, Any] = await self._store.save_workspace_endpoint(
            workspace_id,
            base_url=url,
            enabled=enabled,
            allow_custom_workflows=allow_custom_workflows,
            bearer_token=bearer_token,
            webhook_secret=webhook_secret,
        )
        return result

    async def resolve(
        self,
        workspace_id: str,
        *,
        custom_workflow: bool = False,
        reserve_images: int = 0,
        reserve_loras: int = 0,
    ) -> GpuEndpointConfig:
        ws_row = await self._store.get_workspace_endpoint(workspace_id)
        if ws_row and ws_row.get("enabled") and ws_row.get("base_url"):
            if custom_workflow and not ws_row.get("allow_custom_workflows"):
                raise ForbiddenError(
                    "Custom workflows are turned off for this workspace's picture server."
                )
            return GpuEndpointConfig(
                tier="workspace",
                base_url=str(ws_row["base_url"]),
                bearer_token=str(ws_row.get("bearer_token") or ""),
                webhook_secret=str(ws_row.get("webhook_secret") or ""),
                allow_custom_workflows=bool(ws_row.get("allow_custom_workflows")),
            )

        site_row = await self._store.get_site_setup()
        if not site_row or not site_row.get("enabled") or not site_row.get("base_url"):
            raise CapabilityUnavailableError(
                "No picture server is configured yet. Connect your own GPU server or ask the site operator."
            )
        if custom_workflow:
            raise ForbiddenError(
                "Custom workflows are only allowed on your workspace's own picture server."
            )
        day = today_utc()
        img_cap = int(site_row.get("daily_image_quota") or 0)
        lora_cap = int(site_row.get("daily_lora_quota") or 0)
        if reserve_images > 0 or reserve_loras > 0:
            allowed, img_used, lora_used = await self._store.reserve_usage(
                workspace_id,
                day,
                images=reserve_images,
                loras=reserve_loras,
                image_cap=img_cap,
                lora_cap=lora_cap,
            )
            if not allowed:
                if reserve_images > 0 and img_used + reserve_images > img_cap:
                    raise RateLimitedError(
                        f"Daily site picture quota reached ({img_used}/{img_cap}). "
                        "Connect your own GPU server to continue."
                    )
                raise RateLimitedError(
                    f"Daily site LoRA training quota reached ({lora_used}/{lora_cap}). "
                    "Connect your own GPU server to continue."
                )
        return GpuEndpointConfig(
            tier="site",
            base_url=str(site_row["base_url"]),
            bearer_token=str(site_row.get("bearer_token") or ""),
            webhook_secret=str(site_row.get("webhook_secret") or ""),
            allow_custom_workflows=False,
            daily_image_quota=img_cap,
            daily_lora_quota=lora_cap,
        )


__all__ = ["GpuRoutingService"]
