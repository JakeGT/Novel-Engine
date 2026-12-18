# Novel Engine GPU Media Microservice (`gpu_service/`)

This directory provides a standalone Docker Compose configuration for running the compute-heavy ComfyUI + LoRA training service on a personal workstation GPU or a rented cloud GPU, while keeping Novel Engine Core small and CPU-only (ADR-028).

## Connection options

- **Tailscale:** Keep the port bound to `127.0.0.1:8090` (or the Tailscale interface) and register your private `https://<node>.ts.net` endpoint on your workspace's BYO GPU settings in self-hosted mode.
- **Cloudflare Tunnel:** Expose `http://127.0.0.1:8090` through `cloudflared` under HTTPS so hosted Core instances can validate the public TLS hostname through SSRF protections.
- **Cloud GPU:** Deploy `gpu_service/Dockerfile` on a GPU host behind HTTPS with strong `GPU_SERVICE_BEARER_TOKEN` and `GPU_SERVICE_WEBHOOK_SECRET` values.

## Security rules

- Leave `GPU_SERVICE_ALLOW_CUSTOM_WORKFLOWS=false` on shared/site GPUs. Enable it only on a single workspace's own self-hosted GPU instance.
- All object transfers between Cloudflare R2 and `gpu_service/` use client-side chunked AES-256-GCM (`NVLE1`) with per-job data keys only; `gpu_service/` never holds `OBJECT_STORAGE_KEK` or `CREDENTIAL_KEK`.
