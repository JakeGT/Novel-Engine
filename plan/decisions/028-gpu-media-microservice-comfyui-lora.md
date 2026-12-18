# ADR-028: Separate GPU media microservice for ComfyUI image generation and LoRA training

- Status: Proposed (2026-12-18)
- Date: 2026-12-18
- Owners: project owner, implementer
- Related backlog: VIS-001, VIS-002, VIS-003, VIS-004, VIS-005, VIS-006
- Builds on: ADR-008 (open-source and BYOK hosted distribution), ADR-010 (multimodal media authority),
  ADR-020 (story time and what-ifs), ADR-022 (background jobs), ADR-026 (encrypted Cloudflare R2),
  ADR-027 (agent harness tool registry), `backend/adapters/image_processor.py`

## Context

Novel Engine currently accepts author-uploaded pictures, processes them in a sandboxed subprocess
(`SubprocessImageProcessor`), marks regions, attaches time/branch/secrecy-scoped links to entities
and scenes, and runs vision-model descriptions and visual continuity checks. Authors cannot yet
generate story-consistent visual assets (character portraits, items, locations, scenes) or train
reusable LoRA adapters directly from their story bible and visual references.

Image generation (ComfyUI) and LoRA training (`ostris/ai-toolkit`, `kohya_ss`) require heavy CUDA
dependencies and GPU VRAM that do not belong inside Novel Engine Core's lightweight 1 GB CPU server
image (`Dockerfile`). Operators and authors need to run Novel Engine Core on a modest VPS or cloud
container while placing GPU compute on a completely separate machine—either a personal GPU PC
(reached over Tailscale or Cloudflare Tunnel) or a rented cloud GPU.

## Decision

### 1. Separate inbound-push GPU microservice inside this monorepo (`gpu_service/`)

Add a standalone, independently deployable package `gpu_service/` (alongside `connector/`) with its
own CUDA/Python `Dockerfile` and dependency metadata, keeping Core's container free of PyTorch and
CUDA:

- **Transport & auth:** Novel Engine Core pushes jobs to `gpu_service/` over HTTPS using bearer
  token authentication (and optional HMAC-signed webhook callbacks back to Core for completion/step
  updates, alongside polling fallback). Personal GPU machines are exposed safely to Core via
  Cloudflare Tunnel or Tailscale (no raw public HTTP ports).
- **Versioned HTTP API (`/v1`):**
  - `GET /v1/capabilities` — reports GPU hardware summary, installed base checkpoints, **curated
    workflow catalog** (IDs, versions, visual themes, task types, typed input schemas), trainer
    backends supported, queue depth, and `allow_custom_workflows: bool`.
  - `POST /v1/jobs/generate` — submits a parameterized generation job referencing a workflow
    template ID/version (or custom graph only when `allow_custom_workflows` is enabled), typed
    parameters, and encrypted input/output transfer descriptors (ADR-026).
  - `POST /v1/jobs/train-lora` — submits a LoRA training job with an encrypted dataset manifest
    descriptor, target base checkpoint, trigger word, hyperparameters, validation prompt set, and
    encrypted output upload descriptors.
  - `GET /v1/jobs/{job_id}` and `GET /v1/jobs/{job_id}/events` (SSE) — live step, loss, and preview
    progress.
  - `POST /v1/jobs/{job_id}/cancel` — interrupts ComfyUI (`/interrupt`) or gracefully terminates the
    active trainer subprocess.
- **Unified VRAM-aware GPU job queue:** Inside `gpu_service/`, one scheduler serializes ComfyUI
  inference jobs and dedicated LoRA trainer subprocesses (`ostris/ai-toolkit` / `kohya_ss`) behind a
  single GPU lock/slot policy so training and inference never OOM-collide on the same VRAM.
- **Ephemeral, tenant-isolated weight handling:** LoRAs downloaded via ADR-026 presigned R2 URLs are
  decrypted into workspace-isolated temporary paths, cached locally by SHA-256 only under a strict
  LRU policy, and **never** left discoverable across tenants; on shared site-level GPUs, LoRA files
  are evicted or isolated per job/workspace namespace.

### 2. Curated theme-based workflow catalog (no arbitrary workflows on shared GPUs)

- **Hosted / shared GPU rule:** Arbitrary user-uploaded ComfyUI workflow JSONs are **disabled**.
  Custom ComfyUI nodes can execute arbitrary Python or read host files, and raw node graphs break
  UX for ordinary authors.
- **Iterative theme catalog:** `gpu_service/` ships and advertises a versioned catalog of tested
  ComfyUI API workflows grouped by **visual theme** (e.g., Anime/Manga/Manhwa, Western animation,
  Realism, Painterly/Illustration) and **task** (`portrait`, `turnaround-sheet`, `item`, `location`,
  `scene-compose`, `inpaint-fix`). New experimental workflows are added and versioned as catalog
  entries (e.g., `anime-scene-compose/2`) without schema migrations in Core.
- **Self-hosted exception:** Custom workflow JSON execution is allowed **only** when a workspace
  connects its own self-hosted `gpu_service/` instance that explicitly sets
  `GPU_ALLOW_CUSTOM_WORKFLOWS=true` (and the workspace admin opts in).

### 3. Two-tier multi-tenant GPU routing

Matching Novel Engine's existing site-vs-workspace settings pattern and ADR-008 (no billing):

1. **Optional site-level GPU microservice:** Configured by the site operator (e.g., the owner's own
   GPU PC or cloud GPU shared with invited friends). Enforces per-workspace daily image-generation
   and LoRA-training quotas, allows **curated catalog workflows only**, and enforces strict tenant
   cache isolation.
2. **Per-workspace BYO GPU endpoint:** A workspace owner may register their own `gpu_service/`
   HTTPS URL and auth token (stored envelope-encrypted in `CredentialVaultPort`, with SSRF
   validation refusing loopback/private/metadata targets in hosted mode unless explicitly
   allowlisted by the operator). A workspace's own GPU endpoint bypasses shared site quotas and
   unlocks custom workflows if that instance advertises `allow_custom_workflows=true`.
3. **Port boundary in Core:** Core talks exclusively through `ImageGenerationPort` and
   `LoraTrainingPort` in `backend/ports.py`, allowing future BYOK serverless cloud GPU adapters
   (e.g., RunPod Serverless, Modal, fal.ai) without changing services or UI.

### 4. Canon-grounded visual domain model and guided semi-automated LoRA pipeline

Add project-scoped, versioned visual domain tables (all registered in `canon_tables.py`):

- **`VisualStyle`** (project or arc scope): selects a theme/workflow family, base checkpoint ID and
  hash, optional global Style LoRA, palette/lighting notes, and default aspect ratios.
- **`LoraAdapter`** (entity—character, location, item—or style/theme scope, **with story-time
  `applies_from`/`applies_until` and `branch_id`**): stores `trigger_word` (collision-free per
  project), `base_model_family` + hash, `default_strength`, encrypted `.safetensors` `object_key` +
  SHA-256, immutable `training_manifest` (exact `MediaAssetVersion` IDs, marked region IDs,
  captions, hyperparameters), validation grid asset IDs, and lifecycle (`training`, `evaluating`,
  `active`, `retired`, `failed`).
- **`VisualDraft`** (entity or scene `plan_item`): holds 1–4 generated candidate images plus an
  **explainable visual context manifest** (accepted canon facts used, story time, branch, POV/secret
  exclusions, active LoRAs + weights, reference pictures, prompt, seed, workflow ID/version, base
  checkpoint hash). Keeping a draft creates an immutable `MediaAssetVersion` (`source="generated"`)
  and reviewed `AssetLink`; discarding lets `make retention` purge it.

**Guided semi-automated LoRA workflow with explicit author gates:**

1. **Bootstrap:** Compile a canon-grounded prompt from accepted appearance/item/location facts (at
   the chosen story time and branch, respecting secrecy rules) + `VisualStyle`, and run a curated
   `turnaround-sheet` / variation workflow (or use author-uploaded references).
2. **Author Gate 1 — Curate & Caption:** Author selects on-model frames/regions from the gallery;
   Novel Engine's existing vision-description path can auto-draft LoRA training captions (including
   the trigger word, omitting fixed identity traits, and describing variable poses/outfits/lighting)
   for the author to edit before locking the immutable dataset manifest.
3. **Train:** Core creates a leased background job (`lora_train`, with extended heartbeat support
   for 15–90 minute runs and separate GPU concurrency limits), uploads/links the encrypted dataset
   in R2 (ADR-026), and dispatches to `gpu_service/`.
4. **Author Gate 2 — Validate & Activate:** On training completion, `gpu_service/` generates a
   4-prompt validation grid (neutral, full body, alternate outfit/lighting, side profile); Core
   optionally runs its existing vision-continuity check against canon facts. Only after the author
   reviews and clicks **Activate** does the LoRA become active for its entity/theme and time window.

**Multi-entity scene composition & safety:**

- Scene workflows prevent multi-LoRA concept bleed via **regional conditioning / attention masking**
  or **multi-pass composition** (background location pass → masked character/item passes → light
  Style-LoRA harmonization pass), using reference-image conditioning (IP-Adapter / Redux / Kontext)
  for minor one-off props instead of training unnecessary LoRAs.
- **Mandatory metadata stripping:** Every generated image returned from `gpu_service/` passes
  through `SubprocessImageProcessor` (`backend/adapters/image_processor.py`) before storage/serving,
  stripping ComfyUI's embedded PNG `tEXt` prompt/workflow chunks (preventing secret/prompt leaks in
  exported images) while Core retains the exact recipe privately in PostgreSQL.

## Alternatives considered

### Alternative A: Outbound pull-worker connector (extending `connector/`, ADR-025)

- **Benefits:** No Tailscale or Cloudflare Tunnel needed on a personal PC.
- **Why not selected:** Owner prefers an explicit inbound push HTTP microservice behind Tailscale /
  Cloudflare Tunnel for simpler synchronous capability discovery, SSE progress streaming, and clean
  parity with cloud GPU hosts. Keeping `ImageGenerationPort` / `LoraTrainingPort` protocol-neutral
  leaves room for an outbound pull adapter later if needed.

### Alternative B: Bundle ComfyUI inside Novel Engine Core's container

- **Benefits:** Single container deployment.
- **Why not selected:** Forces multi-gigabyte PyTorch/CUDA layers and GPU hardware requirements onto
  Core, breaking lightweight VPS and cloud container hosting.

### Alternative C: Fully automated one-click LoRA training without mid-pipeline curation

- **Benefits:** Fewer clicks.
- **Why not selected:** A single off-model bootstrap frame (wrong scar, wrong clothing baked into
  identity) poisons a 45-minute LoRA training run. Explicit author curation before training and
  validation review before activation saves GPU time and preserves visual canon fidelity.

## Consequences

### Positive

- Novel Engine Core stays small, CPU-only, and deployable on any VPS or cloud container.
- Authors can run heavy ComfyUI + LoRA workloads on a personal GPU or any cloud GPU without changing
  Core code, while keeping all data encrypted in R2 (ADR-026).
- Story-time and What-If branch scoping apply to visual identity (LoRAs) just as they apply to facts
  and portraits.
- Theme-based workflow catalog lets the team iterate safely across Anime/Manga/Manhwa, Western
  animation, Realism, and painterly styles without exposing raw node execution on shared GPUs.

### Negative

- Introduces a second deployable service (`gpu_service/`) to version, containerize, and monitor.
- Long-running LoRA jobs require careful lease renewal, cancellation handling, and webhook/poll
  reconciliation when a home GPU goes offline mid-run.
- Multi-character regional ComfyUI workflows require real-GPU tuning per visual theme (untested
  until run on real hardware; hermetic CI tests the contract and orchestration with deterministic
  fakes only).

### Follow-up work

- Migrations for `gpu_endpoints`, `visual_styles`, `lora_adapters`, `lora_datasets`, and
  `visual_drafts` (all added to `canon_tables.py`).
- Add `ImageGenerationPort` and `LoraTrainingPort` to `backend/ports.py` with deterministic fakes.
- Scaffold `gpu_service/` package, ComfyUI client, trainer wrapper, VRAM job queue, encrypted R2
  streaming helper, theme workflow catalog, and CUDA `Dockerfile`.
- Add `/health/capabilities` GPU status reporting, retention rules for discarded visual drafts and
  orphaned LoRA objects, and operator runbook `plan/runbooks/gpu-media-service.md`.

## Validation

- Hermetic unit, contract, and Playwright tests using deterministic fake `ImageGenerationPort` and
  `LoraTrainingPort` adapters covering: capability discovery, curated workflow validation, refusal
  of custom workflows on site-level GPUs, SSRF refusal on workspace BYO URLs, canon-grounded visual
  prompt assembly respecting story-time and POV/secrecy gates, PNG metadata stripping via
  `SubprocessImageProcessor`, two-gate LoRA lifecycle, and time-window LoRA auto-selection.
- Live GPU integration verification (on personal GPU or cloud GPU) covering real ComfyUI theme
  workflows, `ai-toolkit`/`kohya_ss` training round-trip, encrypted R2 transfer, and mid-run
  cancellation/disconnect recovery.
