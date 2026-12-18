"""Entrypoint for running the standalone GPU media microservice."""

from __future__ import annotations

import uvicorn

from gpu_service.app import create_gpu_app
from gpu_service.config import GpuServiceSettings


def main() -> None:
    cfg = GpuServiceSettings.from_env()
    app = create_gpu_app(cfg)
    uvicorn.run(app, host=cfg.host, port=cfg.port)


if __name__ == "__main__":
    main()
