"""HTTP bridge to a local ComfyUI server with deterministic stand-in mode (ADR-028)."""

from __future__ import annotations

import asyncio
import hashlib
import io
import struct
import zlib
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from PIL import Image


def _stand_in_png(width: int = 64, height: int = 64, seed: int = 42) -> bytes:
    color = ((seed * 37) % 200 + 30, (seed * 73) % 200 + 30, (seed * 19) % 200 + 30)
    img = Image.new("RGB", (min(width, 256), min(height, 256)), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    raw = buf.getvalue()
    # Embed realistic tEXt chunk so downstream stripping can always be verified.
    payload = b'prompt\x00{"comfy_stand_in":true}'
    crc = zlib.crc32(b"tEXt" + payload) & 0xFFFFFFFF
    chunk = struct.pack(">I", len(payload)) + b"tEXt" + payload + struct.pack(">I", crc)
    return raw[:-12] + chunk + raw[-12:]


class ComfyClient:
    def __init__(
        self,
        *,
        base_url: str = "http://127.0.0.1:8188",
        stand_in_mode: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._stand_in_mode = stand_in_mode
        self._transport = transport

    async def execute_workflow(
        self,
        workflow: dict[str, Any],
        *,
        count: int = 1,
        width: int = 64,
        height: int = 64,
        seed: int = 42,
        report: Callable[[str, int], Awaitable[None]],
    ) -> list[dict[str, Any]]:
        if self._stand_in_mode:
            await report("Running stand-in diffusion", 40)
            await asyncio.sleep(0.02)
            outputs: list[dict[str, Any]] = []
            for idx in range(max(1, min(4, count))):
                png = _stand_in_png(width=width, height=height, seed=seed + idx)
                outputs.append(
                    {
                        "index": idx,
                        "png_b64_sha256": hashlib.sha256(png).hexdigest(),
                        "width": min(width, 256),
                        "height": min(height, 256),
                        "seed": seed + idx,
                        "png_bytes": png,
                        "png_bytes_len": len(png),
                        "workflow_nodes": len(workflow),
                    }
                )
            await report("Encoding outputs", 85)
            return outputs

        async with httpx.AsyncClient(
            base_url=self._base_url, timeout=300.0, transport=self._transport
        ) as client:
            await report("Submitting graph to ComfyUI", 15)
            resp = await client.post("/prompt", json={"prompt": workflow})
            resp.raise_for_status()
            prompt_id = str(resp.json()["prompt_id"])
            await report("Sampling", 50)
            for _ in range(120):
                hist = await client.get(f"/history/{prompt_id}")
                if hist.status_code == 200:
                    entry = hist.json().get(prompt_id)
                    if entry:
                        imgs: list[dict[str, Any]] = []
                        for node_out in (entry.get("outputs") or {}).values():
                            for img_meta in node_out.get("images") or []:
                                view = await client.get(
                                    "/view",
                                    params={
                                        "filename": img_meta["filename"],
                                        "subfolder": img_meta.get("subfolder", ""),
                                        "type": img_meta.get("type", "output"),
                                    },
                                )
                                view.raise_for_status()
                                raw = view.content
                                imgs.append(
                                    {
                                        "index": len(imgs),
                                        "sha256": hashlib.sha256(raw).hexdigest(),
                                        "width": width,
                                        "height": height,
                                        "seed": seed,
                                        "png_bytes": raw,
                                        "png_bytes_len": len(raw),
                                    }
                                )
                        return imgs
                await asyncio.sleep(1.0)
        raise TimeoutError("ComfyUI prompt timed out")

    async def interrupt(self) -> None:
        if self._stand_in_mode:
            return
        async with httpx.AsyncClient(
            base_url=self._base_url, timeout=10.0, transport=self._transport
        ) as client:
            await client.post("/interrupt")


__all__ = ["ComfyClient"]
