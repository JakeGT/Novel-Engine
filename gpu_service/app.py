"""FastAPI HTTP server for the standalone GPU media microservice (ADR-028)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import socket
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from gpu_service.comfy_client import ComfyClient
from gpu_service.config import GpuServiceSettings
from gpu_service.queue import GpuQueuedJob, VramJobQueue
from gpu_service.trainer import LoraTrainer
from gpu_service.workflows import CompositionSlot, WorkflowParams, build_workflow, catalog_summary

logger = logging.getLogger(__name__)

_CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")
_BLOCKED_METADATA_HOSTS = frozenset(
    {
        "metadata.google.internal",
        "metadata.goog",
        "metadata.internal",
        "instance-data",
        "instance-data.ec2.internal",
    }
)


def _check_callback_ips(addrs: list[str]) -> bool:
    if not addrs:
        return False
    for addr in addrs:
        try:
            ip = ipaddress.ip_address(addr.split("%", 1)[0])
        except ValueError:
            return False
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
            or (isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NETWORK)
        ):
            return False
    return True


async def _is_safe_callback_url(url: str, *, allow_private: bool = False) -> bool:
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in ("https", "http"):
        return False
    if parsed.username or parsed.password:
        return False
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host or host in _BLOCKED_METADATA_HOSTS:
        return False
    if allow_private:
        return True
    if parsed.scheme != "https":
        return False
    if host in ("localhost", "localhost.localdomain") or host.endswith((".localhost", ".internal")):
        return False
    try:
        addrs = [str(ipaddress.ip_address(host))]
    except ValueError:
        try:
            infos = await asyncio.to_thread(
                socket.getaddrinfo, host, parsed.port or 443, type=socket.SOCK_STREAM
            )
            addrs = [str(info[4][0]) for info in infos if info[4]]
        except OSError:
            return False
    return _check_callback_ips(addrs)


class GenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace_id: str = "default"
    theme_id: str = "realism"
    task: str = "portrait"
    prompt: str = Field(min_length=1, max_length=4000)
    negative_prompt: str = ""
    width: int = 64
    height: int = 64
    steps: int = 24
    cfg: float = Field(default=5.5, allow_inf_nan=False)
    seed: int | None = 42
    count: int = Field(default=1, ge=1, le=4)
    checkpoint: str | None = None
    loras: list[dict[str, Any]] = Field(default_factory=list)
    composition_slots: list[CompositionSlot] = Field(default_factory=list)
    inpaint_region: tuple[float, float, float, float] | None = None
    denoise: float = Field(default=0.65, allow_inf_nan=False)
    custom_workflow: dict[str, Any] | None = None
    callback_url: str | None = None


class TrainLoraRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace_id: str = "default"
    trigger_word: str = Field(min_length=1, max_length=120)
    base_checkpoint: str = "flux-dev-v1"
    steps: int = Field(default=800, ge=10, le=10_000)
    callback_url: str | None = None


def create_gpu_app(settings: GpuServiceSettings | None = None) -> FastAPI:
    cfg = settings or GpuServiceSettings.from_env()
    app = FastAPI(title="Novel Engine GPU Media Service", version="0.1.0")
    queue = VramJobQueue()
    comfy = ComfyClient(base_url=cfg.comfy_url, stand_in_mode=cfg.stand_in_mode)
    trainer = LoraTrainer(backend=cfg.trainer_backend, stand_in_mode=cfg.stand_in_mode)
    app.state.queue = queue
    app.state.settings = cfg

    async def require_bearer(authorization: str | None = Header(default=None)) -> None:
        if not cfg.bearer_token:
            return
        expected = f"Bearer {cfg.bearer_token}"
        if not authorization or not hmac.compare_digest(authorization, expected):
            raise HTTPException(status_code=401, detail="Invalid bearer token")

    async def _send_callback(url: str | None, job: GpuQueuedJob) -> None:
        if not url or not cfg.webhook_secret:
            return
        if not await _is_safe_callback_url(url, allow_private=cfg.stand_in_mode):
            return
        raw = json.dumps(job.to_dict(), sort_keys=True).encode("utf-8")
        sig = hmac.new(cfg.webhook_secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
        try:
            async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
                resp = await client.post(
                    url,
                    content=raw,
                    headers={"Content-Type": "application/json", "X-Gpu-Signature": sig},
                )
                if resp.status_code >= 400:
                    logger.warning(
                        "gpu.webhook_rejected job_id=%s status=%d", job.job_id, resp.status_code
                    )
        except httpx.HTTPError:
            logger.warning("gpu.webhook_delivery_failed job_id=%s", job.job_id, exc_info=True)

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"ok": True, "worker_label": cfg.worker_label, "stand_in": cfg.stand_in_mode}

    @app.get("/v1/capabilities", dependencies=[Depends(require_bearer)])
    async def capabilities() -> dict[str, Any]:
        summary = catalog_summary()
        return {
            **summary,
            "allow_custom_workflows": cfg.allow_custom_workflows,
            "trainer_backends": ["ai-toolkit", "kohya-ss"],
            "worker_label": cfg.worker_label,
        }

    @app.post("/v1/generate", status_code=202, dependencies=[Depends(require_bearer)])
    async def generate(body: GenerateRequest) -> dict[str, Any]:
        if body.callback_url and not await _is_safe_callback_url(
            body.callback_url, allow_private=cfg.stand_in_mode
        ):
            raise HTTPException(status_code=422, detail="Unsafe callback URL.")
        resolved_seed = body.seed if body.seed is not None else 42
        if body.custom_workflow is not None:
            if not cfg.allow_custom_workflows:
                raise HTTPException(
                    status_code=403,
                    detail="Custom workflows are disabled on this GPU server.",
                )
            workflow = body.custom_workflow
        else:
            try:
                params = WorkflowParams(
                    theme_id=body.theme_id,
                    task=body.task,
                    prompt=body.prompt,
                    negative_prompt=body.negative_prompt,
                    width=body.width,
                    height=body.height,
                    steps=body.steps,
                    cfg=body.cfg,
                    seed=resolved_seed,
                    checkpoint=body.checkpoint,
                    loras=body.loras,
                    composition_slots=body.composition_slots,
                    inpaint_region=body.inpaint_region,
                    denoise=body.denoise,
                )
                workflow = build_workflow(params)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

        async def _work(
            _job: GpuQueuedJob, report: Callable[[str, int], Awaitable[None]]
        ) -> list[dict[str, Any]]:
            return await comfy.execute_workflow(
                workflow,
                count=body.count,
                width=body.width,
                height=body.height,
                seed=resolved_seed,
                report=report,
            )

        async def _done(job: GpuQueuedJob) -> None:
            await _send_callback(body.callback_url, job)

        job = queue.submit(
            kind="generate",
            workspace_id=body.workspace_id,
            work=_work,
            on_finish=_done,
        )
        return job.to_dict()

    @app.post("/v1/loras/train", status_code=202, dependencies=[Depends(require_bearer)])
    async def train_lora(body: TrainLoraRequest) -> dict[str, Any]:
        if body.callback_url and not await _is_safe_callback_url(
            body.callback_url, allow_private=cfg.stand_in_mode
        ):
            raise HTTPException(status_code=422, detail="Unsafe callback URL.")

        async def _work(
            _job: GpuQueuedJob, report: Callable[[str, int], Awaitable[None]]
        ) -> list[dict[str, Any]]:
            return await trainer.train(
                trigger_word=body.trigger_word,
                base_checkpoint=body.base_checkpoint,
                steps=body.steps,
                report=report,
            )

        async def _done(job: GpuQueuedJob) -> None:
            await _send_callback(body.callback_url, job)

        job = queue.submit(
            kind="train",
            workspace_id=body.workspace_id,
            work=_work,
            on_finish=_done,
        )
        return job.to_dict()

    @app.get("/v1/jobs/{job_id}", dependencies=[Depends(require_bearer)])
    async def job_status(job_id: str) -> dict[str, Any]:
        job = queue.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        return job.to_dict()

    @app.get("/v1/jobs/{job_id}/events", dependencies=[Depends(require_bearer)])
    async def job_events(job_id: str) -> StreamingResponse:
        job = queue.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")

        async def _sse() -> AsyncIterator[str]:
            for event in list(job.events):
                yield f"data: {json.dumps(event)}\n\n"

        return StreamingResponse(_sse(), media_type="text/event-stream")

    @app.post("/v1/jobs/{job_id}/cancel", dependencies=[Depends(require_bearer)])
    async def cancel_job(job_id: str) -> dict[str, Any]:
        existing = queue.get(job_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Job not found")
        was_running = existing.status == "running"
        queue.cancel(job_id)
        if was_running:
            await comfy.interrupt()
        job = queue.get(job_id)
        return job.to_dict() if job else {"job_id": job_id, "status": "cancelled"}

    return app


__all__ = ["GenerateRequest", "TrainLoraRequest", "create_gpu_app"]
