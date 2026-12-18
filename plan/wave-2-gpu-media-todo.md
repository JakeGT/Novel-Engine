# Wave 2 implementation plan: separate GPU media microservice (ComfyUI + LoRA training) and archive v5

- Status: Implemented (2026-12-18, Slices 2A–2F on `plan-agent-harness-gpu-media`). All automated unit, contract, component, and database integration tests pass against `FakeGpuMediaAdapter`, `ScriptedAIGateway`, and real `SubprocessImageProcessor`; real CUDA/ComfyUI/trainer hardware rehearsal and live vision-model output checks remain open owner gates.
- Governing decisions: [ADR-028](decisions/028-gpu-media-microservice-comfyui-lora.md),
  [ADR-026](decisions/026-encrypted-r2-object-storage.md), ADR-008, ADR-010, ADR-020, ADR-022.
- Governing design docs: `17-multimodal-context.md`, `19-assistant-first-experience.md`,
  `21-intuitive-design-rules.md`.
- Related backlog: `VIS-001`, `VIS-002`, `VIS-003`, `VIS-004`, `VIS-005`, `VIS-006`, `CAN-010`.

All automated CI tests (`make check`, `make test-integration`, `make e2e`) remain 100% hermetic using
deterministic fake `ImageGenerationPort` and `LoraTrainingPort` adapters (emitting tiny synthetic
PNGs and dummy `.safetensors` hashes). Real GPU verification is a separate manual/owner gate.

---

## Slice 2A — Core visual domain, ports, and two-tier GPU routing (`VIS-001`, ADR-028)

Establishes Core's database schema, port protocols, SSRF-safe routing, and quota enforcement before
connecting any real GPU hardware.

- [ ] **Ports (`backend/ports.py`):** define `ImageGenerationPort` (`capabilities`, `submit_generate`,
      `job_status`, `stream_events`, `cancel`) and `LoraTrainingPort` (`submit_train`, `job_status`,
      `stream_events`, `cancel`), plus deterministic in-memory fakes for hermetic tests.
- [ ] **Migration (`0068_visual_generation`):** add `gpu_endpoints`, `visual_styles`,
      `lora_adapters`, `lora_datasets`, and `visual_drafts` (storing story-time `applies_from`/
      `applies_until`, `branch_id`, immutable `training_manifest`, and explainable visual context
      manifests); register every project-owned table in `backend/adapters/canon_tables.py`.
- [ ] **Two-tier GPU routing (`backend/services/gpu_routing.py`):**
      - Optional site-level GPU endpoint configured by the operator with per-workspace daily
        generation/training quotas and hard refusal of custom workflows.
      - Per-workspace BYO GPU endpoint (URL + bearer token encrypted in `CredentialVaultPort`),
        SSRF-validated in hosted mode, bypassing site quotas and allowing custom workflows only when
        that instance advertises `allow_custom_workflows=true`.
- [ ] **HTTP client adapter (`backend/adapters/gpu_http.py`):** implements `ImageGenerationPort`
      and `LoraTrainingPort` over HTTPS against `gpu_service/`'s `/v1` API, including HMAC-signed
      callback verification and encrypted R2 / local-HTTP transfer descriptor assembly (ADR-026).
- [ ] **Tests:** unit & contract tests covering two-tier routing precedence, site quota limits,
      refusal of custom workflows on site GPUs, SSRF blocking on workspace BYO URLs, and workspace
      deletion purging all new tables.

**Acceptance:** Core cleanly resolves site vs. workspace GPU routes, validates capabilities and
quotas, and passes full hermetic contract tests against the fake GPU ports.

---

## Slice 2B — Standalone `gpu_service/` microservice with ComfyUI runner (`VIS-002`, ADR-028)

Builds the separate deployable GPU microservice in this monorepo, keeping Core's Docker image small
and CPU-only.

- [ ] **Package & container scaffold (`gpu_service/`):** create `gpu_service/` with its own
      `pyproject.toml` (or optional dependency group), FastAPI app, bearer auth middleware, HMAC
      webhook signer, and multi-stage CUDA `Dockerfile` + `docker-compose.gpu.yml` example (plus
      Cloudflare Tunnel / Tailscale connection notes).
- [ ] **Unified VRAM job queue (`gpu_service/queue.py`):** single GPU-slot scheduler serializing
      ComfyUI inference and trainer subprocesses so they never OOM-collide, with persistent job
      state, heartbeat/progress SSE (`/v1/jobs/{id}/events`), and clean cancellation (`/interrupt`
      or trainer SIGTERM).
- [ ] **Encrypted transfer client (`gpu_service/crypto_transfer.py`):** shares the ADR-026 chunked
      AES-256-GCM framing to stream encrypted inputs from and outputs to presigned R2 URLs (or Core
      signed local URLs) using only per-job DEKs; workspace-isolated ephemeral scratch directories
      and SHA-256 LRU LoRA caching with tenant eviction on shared GPUs.
- [ ] **Curated theme workflow catalog (`gpu_service/workflows/`):** versioned ComfyUI API-format
      templates grouped by visual theme (`anime-manga`, `western-animation`, `realism`, `painterly`)
      and task (`portrait`, `turnaround-sheet`, `item`, `location`, `scene-compose`, `inpaint-fix`),
      each paired with a strict Pydantic parameter schema advertised on `GET /v1/capabilities`.
- [ ] **ComfyUI bridge (`gpu_service/comfy_client.py`):** injects validated parameters into the
      chosen workflow template, submits to local ComfyUI (`POST /prompt`), relays `/ws` step
      progress, fetches output PNGs, encrypts and uploads them, and reports plaintext/ciphertext
      SHA-256 checksums.
- [ ] **Tests:** contract tests for `gpu_service/` API, auth refusal, custom-workflow flag gating,
      VRAM queue serialization, cancellation, and encrypted R2 round-trip using a fake ComfyUI HTTP
      server.

**Acceptance:** `gpu_service/` builds as an independent container, advertises its curated theme
catalog on `/v1/capabilities`, executes ComfyUI jobs via a serialized GPU queue, and exchanges only
client-side encrypted bytes with R2.

---

## Slice 2C — Canon-grounded image generation & Studio/Entry Visual Drafts (`VIS-003`, ADR-028)

Delivers end-to-end story-consistent image generation for characters, items, locations, and scenes
(before LoRA training).

- [ ] **Visual context & prompt compiler (`backend/services/visual_context.py`):** builds an
      explainable visual context manifest from accepted canon facts (appearance, age, attire, held
      items, setting) at the scene/entity's exact **story time** and **What-If branch**, strictly
      respecting POV/secrecy gates (never leaking secret traits unless explicitly opted in), plus
      applicable reference pictures (`DEPICTS`, `SET_AT`, `MAP_OF`) for IP-Adapter/Redux/Kontext
      conditioning.
- [ ] **Generation workflow & mandatory metadata stripping (`backend/services/visual_service.py`):**
      runs inside `JobRunner` (`visual_generate`), estimates cost/quota upfront, dispatches to
      `ImageGenerationPort`, passes every returned PNG through `SubprocessImageProcessor` (stripping
      ComfyUI `tEXt` prompt/workflow chunks and creating 256px/1024px WebP renditions), and stores
      1–4 candidate `VisualDraft`s.
- [ ] **Keep / Discard & Review boundary:** Keeping a draft registers an immutable
      `MediaAssetVersion` (`source="generated"`, `authority="canonical"` or `"reference"`) and
      creates/proposes the time- and branch-scoped `AssetLink`; discarding lets `make retention`
      clean up encrypted R2 objects.
- [ ] **Agent Harness tool hook:** expose `generate_visual_draft` inside `AgentToolRegistry`
      (ADR-027) so the assistant can propose visual drafts when asked (subject to confirmation
      thresholds).
- [ ] **API & Frontend UI:** `VisualStyle` selector (by theme catalog) in project settings;
      "Generate picture" panel on `EntryPage.tsx` (characters, locations, items) and `StudioPage.tsx`
      (scenes) showing the explainable visual context manifest, live step progress, candidate grid,
      and Keep / Discard / Regenerate actions.
- [ ] **Tests:** contract tests verifying story-time & secrecy filtering in visual prompts, PNG
      `tEXt` metadata stripping, Keep creating `MediaAssetVersion` + `AssetLink`, and Playwright E2E
      against the fake GPU adapter.

**Acceptance:** An author chooses a project visual theme, generates canon-grounded portraits, items,
locations, or scene drafts with an inspectable prompt/context manifest, and keeps or discards
candidates into the story's encrypted media library with zero prompt metadata leaked in served
images.

---

## Slice 2D — Guided semi-automated LoRA training & time-scoped LoRA registry (`VIS-004`, ADR-028)

Adds character, item, location, and theme LoRA training with two explicit author gates.

- [ ] **Bootstrap turnaround/variation sheet flow:** trigger curated `turnaround-sheet` workflows from
      canon + optional reference picture to populate candidate training frames.
- [ ] **Author Gate 1 — Dataset curation & auto-captioning (`backend/services/lora_service.py`):**
      author selects on-model frames/marked regions from the project's gallery; optional vision-model
      captioning drafts LoRA captions (injecting the collision-free project `trigger_word`, omitting
      fixed identity traits, describing variable clothes/pose/lighting) for the author to edit and
      lock into an immutable `lora_datasets` manifest (archived as encrypted bundle in R2).
- [ ] **Trainer runner in `gpu_service/` (`gpu_service/trainer.py`):** wrap `ostris/ai-toolkit`
      (primary, Flux + SDXL) and optional `kohya_ss` behind `LoraTrainingPort`, scheduled in the
      same VRAM queue as ComfyUI, streaming step/loss/sample previews, supporting clean cancel and
      resumable heartbeats for 15–90 minute jobs.
- [ ] **Author Gate 2 — Validation grid & activation:** on training completion, `gpu_service/` runs a
      4-prompt validation grid (close-up, full body, alternate outfit, side profile) and uploads
      encrypted `.safetensors` + grid to R2; Core optionally runs its existing vision-continuity
      check against canon facts; author reviews and clicks **Activate**, attaching optional
      story-time (`applies_from` / `applies_until`) and What-If branch bounds.
- [ ] **Automatic LoRA resolution in `visual_context.py`:** when generating for an entity or scene,
      automatically select active `LoraAdapter`s matching the `VisualStyle`'s base checkpoint,
      branch, and story-time window, displaying every selected LoRA and weight in the visual context
      manifest (with author override).
- [ ] **Tests:** unit tests for trigger-word collision avoidance, base-checkpoint mismatch refusal,
      and story-time LoRA selection (`Young Aria` vs. `Scarred Aria`); contract & Playwright tests
      for bootstrap → curate/caption → train → validation grid → activate against fake trainer.

**Acceptance:** An author can bootstrap and curate a dataset, train a LoRA on the separate GPU
microservice with live progress, review the 4-prompt validation grid, activate it for a specific
story-time window, and see it automatically applied in subsequent generations.

---

## Slice 2E — Multi-LoRA scene composition & visual continuity feedback (`VIS-005`, ADR-028)

Solves multi-character/location/item consistency in full scene illustrations without concept bleed.

- [ ] **Multi-entity ComfyUI composition workflows (`gpu_service/workflows/`):** implement regional
      conditioning (`ConditioningSetMask` / Regional Prompter / Flux regional attention) and
      multi-pass composition graphs (location background pass → masked character/item passes → light
      Style-LoRA harmonization pass), falling back to IP-Adapter/Redux reference conditioning for
      minor props that do not have a trained LoRA.
- [ ] **Visual-consistency verify-and-repair loop:** optionally run Novel Engine's existing vision
      checker on generated drafts against scene canon (eye/hair color, injuries, held items, setting
      details) and offer one-click targeted `inpaint-fix` regeneration on flagged regions.
- [ ] **Tests:** contract tests verifying multi-LoRA parameter assembly, region-mask slot validation,
      and vision-check findings linking directly to draft regions.

**Acceptance:** Scene illustrations combine Project Style + Location + multiple Character/Item LoRAs
via regional/multi-pass workflows with inspectable slot assignments and optional vision-consistency
checks before Keep.

---

## Slice 2F — Archive v5, retention, diagnostics, and runbooks (`VIS-006`, `CAN-010`, ADR-026/028)

Closes operational, backup, and data-ownership guarantees.

- [ ] **Archive format v5 (`backend/services/canon_archive.py`):** always export/restore Wave 1
      inline comments, cited research notes, `VisualStyle` profiles, kept generated pictures, and
      `LoraAdapter` metadata + recipes + dataset manifests; add `--include-loras` / UI toggle for
      opt-in binary `.safetensors` export/restore (listing omitted weights explicitly in the archive
      manifest when excluded); preserve v3 and v4 archive restore compatibility.
- [ ] **Retention, quotas, and diagnostics:** extend `make retention` to purge discarded visual
      drafts, expired dataset bundles, and unreferenced R2 `.safetensors` blobs; surface GPU
      microservice health/capabilities in `/health/capabilities` and `make diagnostics` (host label
      and counts only—never tokens or prompts); write `plan/runbooks/gpu-media-service.md`.
- [ ] **Tests:** archive v3/v4 backward-compatibility tests, archive v5 manifest-only and
      `--include-loras` checksum-verified restore tests, retention orphan cleanup tests, and
      diagnostics redaction tests.

---

## Wave 2 exit criteria

- `make check`, `make test-integration`, `gpu_service/` tests, and Playwright E2E pass hermetically
  against deterministic fakes with zero GPU dependency.
- All Wave 2 tables are covered by workspace/project purge (`canon_tables.py`) and archive v5.
- Real-GPU owner verification gate: run `gpu_service/` on a personal GPU (via Tailscale/Cloudflare
  Tunnel) and/or cloud GPU against encrypted Cloudflare R2 across at least two visual themes (e.g.,
  Anime/Manga and Realism), complete one end-to-end LoRA training + validation cycle, and confirm
  mid-run cancellation and PNG metadata stripping.
