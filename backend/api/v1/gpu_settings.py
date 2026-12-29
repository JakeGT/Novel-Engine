"""Site and workspace GPU server configuration APIs (ADR-028)."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from backend.api.auth import (
    get_workspace_scope,
    require_platform_admin,
    require_platform_admin_read,
    require_workspace_scope,
)
from backend.api.dependencies import get_container
from backend.container import Container
from backend.domain.identity import AccessScope
from backend.domain.tenancy import Permission
from backend.services.auth_service import AuthenticatedSession

router = APIRouter(tags=["gpu"])


class SiteGpuSetupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: str = ""
    enabled: bool = False
    daily_image_quota: int = Field(default=50, ge=0, le=100_000)
    daily_lora_quota: int = Field(default=2, ge=0, le=1000)
    bearer_token: str | None = None
    webhook_secret: str | None = None


class SiteGpuSetupResponse(BaseModel):
    base_url: str
    enabled: bool
    daily_image_quota: int
    daily_lora_quota: int
    bearer_set: bool
    bearer_hint: str
    webhook_secret_set: bool
    webhook_secret_hint: str
    updated_at: datetime | None = None


class WorkspaceGpuEndpointRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: str = ""
    enabled: bool = False
    allow_custom_workflows: bool = False
    bearer_token: str | None = None
    webhook_secret: str | None = None


class WorkspaceGpuEndpointResponse(BaseModel):
    workspace_id: str
    base_url: str
    enabled: bool
    allow_custom_workflows: bool
    bearer_set: bool
    bearer_hint: str
    updated_at: datetime | None = None


async def _authorize_workspace_admin(
    container: Container, scope: AccessScope, workspace_id: str
) -> None:
    if container.settings.is_hosted and container.tenancy_service is not None:
        await container.tenancy_service.require_permission(
            scope, workspace_id, Permission.WORKSPACE_ADMIN
        )


@router.get("/site/gpu-setup", response_model=SiteGpuSetupResponse)
async def get_site_gpu_setup(
    _session: AuthenticatedSession = Depends(require_platform_admin_read),
    container: Container = Depends(get_container),
) -> SiteGpuSetupResponse:
    row = await container.gpu_store.get_site_setup() if container.gpu_store else None
    if not row:
        return SiteGpuSetupResponse(
            base_url="",
            enabled=False,
            daily_image_quota=50,
            daily_lora_quota=2,
            bearer_set=False,
            bearer_hint="",
            webhook_secret_set=False,
            webhook_secret_hint="",
        )
    return SiteGpuSetupResponse(
        base_url=str(row.get("base_url") or ""),
        enabled=bool(row.get("enabled")),
        daily_image_quota=int(row.get("daily_image_quota") or 0),
        daily_lora_quota=int(row.get("daily_lora_quota") or 0),
        bearer_set=bool(row.get("key_last4")),
        bearer_hint=str(row.get("key_last4") or ""),
        webhook_secret_set=bool(row.get("webhook_secret_last4")),
        webhook_secret_hint=str(row.get("webhook_secret_last4") or ""),
        updated_at=row.get("updated_at"),
    )


@router.put("/site/gpu-setup", response_model=SiteGpuSetupResponse)
async def put_site_gpu_setup(
    body: SiteGpuSetupRequest,
    session: AuthenticatedSession = Depends(require_platform_admin),
    container: Container = Depends(get_container),
) -> SiteGpuSetupResponse:
    row = await container.gpu_routing.save_site_setup(
        base_url=body.base_url,
        enabled=body.enabled,
        daily_image_quota=body.daily_image_quota,
        daily_lora_quota=body.daily_lora_quota,
        bearer_token=body.bearer_token,
        webhook_secret=body.webhook_secret,
        updated_by=session.user.id,
    )
    return SiteGpuSetupResponse(
        base_url=str(row.get("base_url") or ""),
        enabled=bool(row.get("enabled")),
        daily_image_quota=int(row.get("daily_image_quota") or 0),
        daily_lora_quota=int(row.get("daily_lora_quota") or 0),
        bearer_set=bool(row.get("key_last4")),
        bearer_hint=str(row.get("key_last4") or ""),
        webhook_secret_set=bool(row.get("webhook_secret_last4")),
        webhook_secret_hint=str(row.get("webhook_secret_last4") or ""),
        updated_at=row.get("updated_at"),
    )


@router.get("/workspaces/{workspace_id}/gpu-endpoint", response_model=WorkspaceGpuEndpointResponse)
async def get_workspace_gpu_endpoint(
    workspace_id: str,
    scope: AccessScope = Depends(get_workspace_scope),
    container: Container = Depends(get_container),
) -> WorkspaceGpuEndpointResponse:
    await _authorize_workspace_admin(container, scope, workspace_id)
    row = (
        await container.gpu_store.get_workspace_endpoint(workspace_id)
        if container.gpu_store
        else None
    )
    if not row:
        return WorkspaceGpuEndpointResponse(
            workspace_id=workspace_id,
            base_url="",
            enabled=False,
            allow_custom_workflows=False,
            bearer_set=False,
            bearer_hint="",
        )
    return WorkspaceGpuEndpointResponse(
        workspace_id=workspace_id,
        base_url=str(row.get("base_url") or ""),
        enabled=bool(row.get("enabled")),
        allow_custom_workflows=bool(row.get("allow_custom_workflows")),
        bearer_set=bool(row.get("key_last4")),
        bearer_hint=str(row.get("key_last4") or ""),
        updated_at=row.get("updated_at"),
    )


@router.put("/workspaces/{workspace_id}/gpu-endpoint", response_model=WorkspaceGpuEndpointResponse)
async def put_workspace_gpu_endpoint(
    workspace_id: str,
    body: WorkspaceGpuEndpointRequest,
    scope: AccessScope = Depends(require_workspace_scope),
    container: Container = Depends(get_container),
) -> WorkspaceGpuEndpointResponse:
    await _authorize_workspace_admin(container, scope, workspace_id)
    row = await container.gpu_routing.save_workspace_endpoint(
        workspace_id,
        base_url=body.base_url,
        enabled=body.enabled,
        allow_custom_workflows=body.allow_custom_workflows,
        bearer_token=body.bearer_token,
        webhook_secret=body.webhook_secret,
    )
    return WorkspaceGpuEndpointResponse(
        workspace_id=workspace_id,
        base_url=str(row.get("base_url") or ""),
        enabled=bool(row.get("enabled")),
        allow_custom_workflows=bool(row.get("allow_custom_workflows")),
        bearer_set=bool(row.get("key_last4")),
        bearer_hint=str(row.get("key_last4") or ""),
        updated_at=row.get("updated_at"),
    )


__all__ = ["router"]
