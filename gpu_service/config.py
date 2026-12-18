"""Configuration for the standalone GPU media microservice (ADR-028).

Environment variables use the ``GPU_SERVICE_`` prefix. Imports perform no I/O.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class GpuServiceSettings:
    bearer_token: str = ""
    webhook_secret: str = ""
    allow_custom_workflows: bool = False
    comfy_url: str = "http://127.0.0.1:8188"
    trainer_backend: str = "ai-toolkit"
    stand_in_mode: bool = False
    scratch_dir: Path = Path("/tmp/novel-engine-gpu-scratch")
    lora_cache_dir: Path = Path("/tmp/novel-engine-gpu-loras")
    lora_cache_max_bytes: int = 8 * 1024 * 1024 * 1024  # 8 GiB
    worker_label: str = "gpu-service"
    host: str = "0.0.0.0"
    port: int = 8090

    @classmethod
    def from_env(cls) -> GpuServiceSettings:
        return cls(
            bearer_token=os.getenv("GPU_SERVICE_BEARER_TOKEN", ""),
            webhook_secret=os.getenv("GPU_SERVICE_WEBHOOK_SECRET", ""),
            allow_custom_workflows=_env_bool("GPU_SERVICE_ALLOW_CUSTOM_WORKFLOWS", False),
            comfy_url=os.getenv("GPU_SERVICE_COMFY_URL", "http://127.0.0.1:8188"),
            trainer_backend=os.getenv("GPU_SERVICE_TRAINER_BACKEND", "ai-toolkit"),
            stand_in_mode=_env_bool("GPU_SERVICE_STAND_IN_MODE", False),
            scratch_dir=Path(os.getenv("GPU_SERVICE_SCRATCH_DIR", "/tmp/novel-engine-gpu-scratch")),
            lora_cache_dir=Path(
                os.getenv("GPU_SERVICE_LORA_CACHE_DIR", "/tmp/novel-engine-gpu-loras")
            ),
            lora_cache_max_bytes=int(
                os.getenv("GPU_SERVICE_LORA_CACHE_MAX_BYTES", str(8 * 1024 * 1024 * 1024))
            ),
            worker_label=os.getenv("GPU_SERVICE_WORKER_LABEL", "gpu-service"),
            host=os.getenv("GPU_SERVICE_HOST", "0.0.0.0"),
            port=int(os.getenv("GPU_SERVICE_PORT", "8090")),
        )


__all__ = ["GpuServiceSettings"]
