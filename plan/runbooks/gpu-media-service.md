# GPU media microservice, visual drafts, and LoRA training (`VIS-001`–`VIS-006`)

Novel Engine keeps its main server CPU-only and delegates image generation and LoRA training to the
standalone `gpu_service/` container. Deploy the updated GPU service before updating Core.
For each `POST /v1/generate`, Core sends `project_id` and a fresh `output_key_b64` over the
authenticated HTTPS connection. Keep request bodies out of logs. The service encrypts each PNG
using ADR-026 `NVLE1` framing, scoped to the workspace, project, job and output index.
Core reads `outputs[].png_nvle1` from `GET /v1/jobs/{job_id}`, decrypts the images, strips
metadata and prepares drafts. A request without a key still returns metadata only.
An older service that returns only image sizes and hashes causes Core to fail the job.

Core stops waiting after five minutes for generation or fifteen minutes for training.
It requests remote cancellation on a timeout or an author stop. The automated tests use a
stand-in for GPU hardware. The live training backend still needs implementation and validation.

## How to notice a problem

- `/health/capabilities` reports `gpu_media.available: false`, or picture generation jobs fail with
  connection errors or quota refusals.
- A LoRA adapter stays in `training` or returns as `needs_retrain` after restoring a manifest-only
  archive.
- Visual drafts pile up as `discarded` or daily workspace quotas fill early.

## Checking the state

Check visual drafts for a story:

```sh
docker compose exec -T postgres psql -U novel -d novel_engine -c \
  "SELECT status, task, count(*) FROM visual_drafts WHERE workspace_id = '<workspace id>' AND project_id = '<project id>' GROUP BY status, task ORDER BY status, task;"
```

Check LoRA adapters and their active windows for a story:

```sh
docker compose exec -T postgres psql -U novel -d novel_engine -c \
  "SELECT id, name, status, base_checkpoint, applies_from, applies_until FROM lora_adapters WHERE workspace_id = '<workspace id>' AND project_id = '<project id>' ORDER BY created_at DESC LIMIT 20;"
```

Check daily GPU usage for a workspace:

```sh
docker compose exec -T postgres psql -U novel -d novel_engine -c \
  "SELECT day, images_used, loras_used FROM gpu_usage_ledger WHERE workspace_id = '<workspace id>' ORDER BY day DESC LIMIT 14;"
```

## Common fixes

1. **GPU container unreachable or stuck:** check `deploy/gpu/docker-compose.gpu.yml` logs on the GPU
   host and call `GET /v1/capabilities` on the GPU service over your private tunnel (Cloudflare
   Tunnel or Tailscale). Only one inference or training job runs on the GPU slot at a time; cancel
   a wedged job via `POST /v1/jobs/<id>/cancel`.
2. **Site quota exhausted:** adjust daily limits under **Site → GPU setup** or point the workspace
   at its own BYO GPU endpoint under **AI assistant → GPU server**.
3. **Custom workflow refused:** site-hosted GPUs always refuse custom workflows. Enable
   `allow_custom_workflows` only on a self-hosted workspace BYO GPU endpoint.
4. **Restored LoRA shows `needs_retrain`:** default archive exports (format v5) omit binary
   `.safetensors` weights and keep dataset manifests, captions, and recipes. Either retrain from
   the locked dataset or re-export with `--include-loras` (`POST /archive/export?include_loras=true`).
5. **Cleaning old discarded drafts:** run `uv run --locked python -m backend.devtools.retention --dry-run`
   (then without `--dry-run`) to purge `discarded` drafts older than `--days`. Active drafts,
   validation grids, dataset bundles, and LoRA weights are excluded from orphan picture cleanup.
6. **Rotating encryption keys:** `make rekey` re-wraps stored GPU bearer/webhook secrets under
   `CREDENTIAL_KEK` and `object_envelopes` DEKs under `OBJECT_STORAGE_KEK` without re-uploading
   blobs.
