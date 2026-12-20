"""HTTPS client adapter for the standalone gpu_service/ microservice (ADR-028)."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from backend.domain.errors import CapabilityUnavailableError
from backend.domain.visuals import GpuCapabilities, GpuEndpointConfig, GpuJobStatus


def sign_webhook_payload(secret: str, raw_body: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()


def verify_webhook_signature(secret: str, raw_body: bytes, signature: str) -> bool:
    if not secret or not signature:
        return False
    expected = sign_webhook_payload(secret, raw_body)
    return hmac.compare_digest(expected, signature.strip().removeprefix("sha256="))


class HttpGpuMediaAdapter:
    """Implements ``ImageGenerationPort`` and ``LoraTrainingPort`` over HTTPS."""

    def __init__(
        self, *, transport: httpx.AsyncBaseTransport | None = None, timeout: float = 60.0
    ) -> None:
        self._transport = transport
        self._timeout = timeout

    def _headers(self, endpoint: GpuEndpointConfig) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if endpoint.bearer_token:
            headers["Authorization"] = f"Bearer {endpoint.bearer_token}"
        return headers

    def _client(self, endpoint: GpuEndpointConfig) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=endpoint.base_url.rstrip("/"),
            headers=self._headers(endpoint),
            timeout=self._timeout,
            transport=self._transport,
            follow_redirects=False,
        )

    async def capabilities(self, endpoint: GpuEndpointConfig) -> GpuCapabilities:
        try:
            async with self._client(endpoint) as client:
                resp = await client.get("/v1/capabilities")
            if resp.status_code >= 400:
                raise CapabilityUnavailableError("The picture server could not be reached.")
            data = resp.json()
        except (httpx.HTTPError, ValueError) as error:
            raise CapabilityUnavailableError("The picture server could not be reached.") from error
        return GpuCapabilities(
            themes=tuple(data.get("themes") or ()),
            tasks=tuple(data.get("tasks") or ()),
            checkpoints=tuple(data.get("checkpoints") or ()),
            allow_custom_workflows=bool(data.get("allow_custom_workflows")),
            trainer_backends=tuple(data.get("trainer_backends") or ("ai-toolkit",)),
            worker_label=str(data.get("worker_label") or "gpu-service"),
        )

    async def submit_generate(
        self, endpoint: GpuEndpointConfig, request: dict[str, Any]
    ) -> dict[str, Any]:
        try:
            async with self._client(endpoint) as client:
                resp = await client.post("/v1/generate", json=request)
            if resp.status_code >= 400:
                raise CapabilityUnavailableError("Could not start picture generation.")
            result: dict[str, Any] = resp.json()
        except (httpx.HTTPError, ValueError) as error:
            raise CapabilityUnavailableError("Could not start picture generation.") from error
        return result

    async def submit_train(
        self, endpoint: GpuEndpointConfig, request: dict[str, Any]
    ) -> dict[str, Any]:
        try:
            async with self._client(endpoint) as client:
                resp = await client.post("/v1/loras/train", json=request)
            if resp.status_code >= 400:
                raise CapabilityUnavailableError("Could not start training.")
            result: dict[str, Any] = resp.json()
        except (httpx.HTTPError, ValueError) as error:
            raise CapabilityUnavailableError("Could not start training.") from error
        return result

    async def job_status(self, endpoint: GpuEndpointConfig, job_id: str) -> GpuJobStatus:
        try:
            async with self._client(endpoint) as client:
                resp = await client.get(f"/v1/jobs/{job_id}")
            if resp.status_code >= 400:
                return GpuJobStatus(job_id=job_id, status="failed", error="unreachable")
            data = resp.json()
        except (httpx.HTTPError, ValueError):
            return GpuJobStatus(job_id=job_id, status="failed", error="unreachable")
        return GpuJobStatus(
            job_id=str(data.get("job_id") or job_id),
            status=str(data.get("status") or "queued"),
            stage=str(data.get("stage") or ""),
            progress=int(data.get("progress") or 0),
            outputs=tuple(data.get("outputs") or ()),
            error=data.get("error"),
        )

    async def stream_events(
        self, endpoint: GpuEndpointConfig, job_id: str
    ) -> AsyncIterator[dict[str, Any]]:
        async with (
            self._client(endpoint) as client,
            client.stream("GET", f"/v1/jobs/{job_id}/events") as resp,
        ):
            async for line in resp.aiter_lines():
                if line.startswith("data:"):
                    raw = line[5:].strip()
                    if raw:
                        yield json.loads(raw)

    async def cancel(self, endpoint: GpuEndpointConfig, job_id: str) -> bool:
        try:
            async with self._client(endpoint) as client:
                resp = await client.post(f"/v1/jobs/{job_id}/cancel")
            return resp.status_code < 400
        except httpx.HTTPError:
            return False


__all__ = ["HttpGpuMediaAdapter", "sign_webhook_payload", "verify_webhook_signature"]
