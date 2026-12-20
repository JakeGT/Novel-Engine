"""LoRA trainer runner wrapping ostris/ai-toolkit (primary) and kohya_ss (optional) (ADR-028)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import struct
from collections.abc import Awaitable, Callable
from typing import Any


def _dummy_safetensors(trigger_word: str) -> bytes:
    header = json.dumps({"__metadata__": {"trigger": trigger_word}}).encode("utf-8")
    return struct.pack("<Q", len(header)) + header + b"\x00" * 64


class LoraTrainer:
    def __init__(self, *, backend: str = "ai-toolkit", stand_in_mode: bool = False) -> None:
        self._backend = backend
        self._stand_in_mode = stand_in_mode

    async def train(
        self,
        *,
        trigger_word: str,
        base_checkpoint: str,
        steps: int,
        report: Callable[[str, int], Awaitable[None]],
    ) -> list[dict[str, Any]]:
        if self._stand_in_mode:
            await report("Preparing dataset", 20)
            await asyncio.sleep(0.02)
            await report(f"Training LoRA ({self._backend}, {steps} steps)", 60)
            await asyncio.sleep(0.02)
            weights = _dummy_safetensors(trigger_word)
            await report("Running 4-prompt validation grid", 90)
            return [
                {
                    "backend": self._backend,
                    "trigger_word": trigger_word,
                    "base_checkpoint": base_checkpoint,
                    "weights_sha256": hashlib.sha256(weights).hexdigest(),
                    "weights_bytes": len(weights),
                    "weights_b64": base64.b64encode(weights).decode("ascii"),
                }
            ]

        raise RuntimeError(
            f"Live trainer backend '{self._backend}' must run in a CUDA container with "
            "GPU_SERVICE_STAND_IN_MODE=false and trainer dependencies installed."
        )


__all__ = ["LoraTrainer"]
