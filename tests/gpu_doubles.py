"""Deterministic fake GPU media adapter for hermetic tests (ADR-028).

Emits valid 64x64 PNGs that intentionally embed a PNG ``tEXt`` chunk mimicking ComfyUI
workflow metadata so tests can verify ``SubprocessImageProcessor`` strips it before
serving or storing canonical pictures.
"""

from __future__ import annotations

import hashlib
import io
import struct
import zlib
from collections.abc import AsyncIterator
from typing import Any

from PIL import Image

from backend.domain.visuals import (
    GpuCapabilities,
    GpuEndpointConfig,
    GpuJobStatus,
    ThemeId,
    VisualTask,
)

FAKE_PNG_TEXT_KEY = b"prompt"
FAKE_PNG_TEXT_VALUE = b'{"secret_workflow":"comfyui_internal_graph"}'


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def make_synthetic_png_with_metadata(
    *,
    width: int = 64,
    height: int = 64,
    color: tuple[int, int, int] = (48, 92, 148),
    text_key: bytes = FAKE_PNG_TEXT_KEY,
    text_value: bytes = FAKE_PNG_TEXT_VALUE,
) -> bytes:
    """Build a valid PNG carrying a ``tEXt`` chunk right before ``IEND``."""
    img = Image.new("RGB", (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    raw = buf.getvalue()
    # Insert tEXt chunk immediately before the 12-byte IEND chunk.
    text_chunk = _png_chunk(b"tEXt", text_key + b"\x00" + text_value)
    return raw[:-12] + text_chunk + raw[-12:]


def make_validation_grid_png() -> bytes:
    """Build a 128x128 4-panel synthetic validation grid PNG with embedded tEXt metadata."""
    grid = Image.new("RGB", (128, 128), (24, 24, 28))
    colors = [(160, 80, 80), (80, 150, 100), (80, 100, 175), (170, 145, 70)]
    for idx, col in enumerate(colors):
        panel = Image.new("RGB", (60, 60), col)
        grid.paste(panel, (2 + (idx % 2) * 64, 2 + (idx // 2) * 64))
    buf = io.BytesIO()
    grid.save(buf, format="PNG")
    raw = buf.getvalue()
    text_chunk = _png_chunk(b"tEXt", b"prompt\x00validation_grid_secret_meta")
    return raw[:-12] + text_chunk + raw[-12:]


def make_dummy_safetensors(seed_label: str = "lora") -> bytes:
    """Deterministic dummy bytes resembling a minimal safetensors header + payload."""
    header = f'{{"__metadata__":{{"label":"{seed_label}"}}}}'.encode()
    return struct.pack("<Q", len(header)) + header + b"\x00" * 64


class FakeGpuMediaAdapter:
    """Implements both ``ImageGenerationPort`` and ``LoraTrainingPort`` in memory."""

    def __init__(self, *, allow_custom_workflows: bool = False) -> None:
        self.allow_custom_workflows = allow_custom_workflows
        self.submitted_generate: list[dict[str, Any]] = []
        self.submitted_train: list[dict[str, Any]] = []
        self.cancelled: list[str] = []
        self._jobs: dict[str, GpuJobStatus] = {}
        self._seq = 0

    def _next_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}_{self._seq:04d}"

    async def capabilities(self, endpoint: GpuEndpointConfig) -> GpuCapabilities:
        return GpuCapabilities(
            themes=tuple(t.value for t in ThemeId),
            tasks=tuple(t.value for t in VisualTask),
            checkpoints=("flux-dev-v1", "illustrious-xl-v1", "sdxl-stylized-v1"),
            allow_custom_workflows=endpoint.allow_custom_workflows or self.allow_custom_workflows,
            trainer_backends=("ai-toolkit", "kohya-ss"),
            worker_label="fake-gpu",
        )

    async def submit_generate(
        self, endpoint: GpuEndpointConfig, request: dict[str, Any]
    ) -> dict[str, Any]:
        job_id = self._next_id("gpugen")
        self.submitted_generate.append({"endpoint": endpoint, "request": request, "job_id": job_id})
        count = max(1, min(4, int(request.get("count", 1))))
        outputs: list[dict[str, Any]] = []
        for idx in range(count):
            png_bytes = make_synthetic_png_with_metadata(color=(40 + idx * 35, 90, 150 - idx * 20))
            outputs.append(
                {
                    "index": idx,
                    "png_bytes": png_bytes,
                    "sha256": hashlib.sha256(png_bytes).hexdigest(),
                    "width": 64,
                    "height": 64,
                    "seed": int(request.get("seed") or (1000 + idx)),
                }
            )
        self._jobs[job_id] = GpuJobStatus(
            job_id=job_id,
            status="succeeded",
            stage="Complete",
            progress=100,
            outputs=tuple(outputs),
        )
        return {"job_id": job_id, "status": "succeeded", "outputs": outputs}

    async def submit_train(
        self, endpoint: GpuEndpointConfig, request: dict[str, Any]
    ) -> dict[str, Any]:
        job_id = self._next_id("gputrain")
        self.submitted_train.append({"endpoint": endpoint, "request": request, "job_id": job_id})
        weights = make_dummy_safetensors(str(request.get("trigger_word") or "lora"))
        grid = make_validation_grid_png()
        output = {
            "weights_bytes": weights,
            "weights_sha256": hashlib.sha256(weights).hexdigest(),
            "validation_grid_bytes": grid,
            "validation_grid_sha256": hashlib.sha256(grid).hexdigest(),
        }
        self._jobs[job_id] = GpuJobStatus(
            job_id=job_id,
            status="succeeded",
            stage="Complete",
            progress=100,
            outputs=(output,),
        )
        return {"job_id": job_id, "status": "succeeded", "outputs": [output]}

    async def job_status(self, endpoint: GpuEndpointConfig, job_id: str) -> GpuJobStatus:
        return self._jobs.get(job_id, GpuJobStatus(job_id=job_id, status="failed", error="missing"))

    async def stream_events(
        self, endpoint: GpuEndpointConfig, job_id: str
    ) -> AsyncIterator[dict[str, Any]]:
        status = await self.job_status(endpoint, job_id)
        yield {"event": "progress", "progress": status.progress, "stage": status.stage}

    async def cancel(self, endpoint: GpuEndpointConfig, job_id: str) -> bool:
        self.cancelled.append(job_id)
        self._jobs[job_id] = GpuJobStatus(job_id=job_id, status="cancelled", stage="Cancelled")
        return True


__all__ = [
    "FAKE_PNG_TEXT_KEY",
    "FAKE_PNG_TEXT_VALUE",
    "FakeGpuMediaAdapter",
    "make_dummy_safetensors",
    "make_synthetic_png_with_metadata",
    "make_validation_grid_png",
]
