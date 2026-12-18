# ADR-026: Encrypted Cloudflare R2 object storage and archive v5 portability

- Status: Proposed (2026-12-18)
- Date: 2026-12-18
- Owners: project owner, implementer
- Related backlog: STR-001, VIS-003, CAN-010, OPS-004
- Builds on: ADR-008 (open-source and hosted share one core), ADR-010 (scoped media evidence),
  ADR-016 (verified archive restore), `backend/core/crypto.py` (envelope encryption and `make rekey`)

## Context

Today, Novel Engine stores media originals, prepared WebP renditions, and archive artifacts on a
local directory via `FilesystemObjectStore` (`backend/adapters/objects.py`, `OBJECT_STORE_DIR`).
Two planned changes outgrow a single local volume:

1. **Portable Core hosting:** Running Novel Engine Core in a cloud container (or migrating between
   VPS hosts) requires durable object storage off the application container's ephemeral disk.
2. **Separate GPU media microservice (ADR-028):** ComfyUI generation and LoRA training run on a
   separate machine (a personal GPU behind Tailscale/Cloudflare Tunnel or a cloud GPU host). Moving
   20–100 MB training datasets and 50–300 MB `.safetensors` LoRA weights through Novel Engine
   Core's FastAPI request workers would bottleneck memory and bandwidth.

At the same time, authors upload private reference art, manuscript exports, and custom-trained
character/world LoRAs. Relying solely on a cloud storage provider's default server-side encryption
is insufficient: if bucket credentials or a presigned URL leak, stored bytes must remain opaque
ciphertext, and cross-tenant object swapping must be cryptographically rejected.

## Decision

### 1. Client-side chunked AES-256-GCM envelope encryption for all R2 objects

Every object uploaded to Cloudflare R2—reference pictures, prepared renditions, generated drafts,
training datasets, LoRA `.safetensors` weights, and stored archive bundles—must be encrypted
client-side before bytes leave the producer:

- **Algorithm:** Chunked AES-256-GCM extending `backend/core/crypto.py` (default chunk size 4 MiB;
  single-chunk objects use the same framing so small images and 300 MB LoRAs share one verifier).
- **Per-object DEK:** Each object receives a fresh random 256-bit data encryption key (DEK), wrapped
  by a rotatable 256-bit KEK (`OBJECT_STORAGE_KEK`, falling back to `CREDENTIAL_KEK` only when
  explicitly configured for single-key local setups; hosted production requires an explicit key).
- **Deterministic chunk nonces and AAD binding:** Each chunk nonce is derived deterministically from
  a random per-object base nonce XOR/combined with the 64-bit chunk index, and authenticated with
  associated data (AAD) binding `(workspace_id, project_id, object_key, chunk_index, is_final)`.
  This prevents cross-tenant object substitution, chunk reordering, and truncation attacks.
- **PostgreSQL envelope ledger (`object_envelopes`):** PostgreSQL owns the wrapped DEK, `key_version`,
  framing version, chunk size, plaintext byte length, plaintext SHA-256, and ciphertext SHA-256.
  `object_envelopes` is registered in `backend/adapters/canon_tables.py` so workspace/project
  deletion and `make reset-dev` purge it cleanly.
- **Zero-reupload key rotation:** `make rekey` is extended to rewrap `object_envelopes` DEKs under
  a new `OBJECT_STORAGE_KEK` version using the same verify-before-write pattern as `rewrap_envelope`
  without re-uploading or rewriting ciphertext in R2.

### 2. Dual `ObjectStorePort` adapters (R2 + local filesystem)

`ObjectStorePort` remains the sole object boundary:

- `OBJECT_STORE_BACKEND=filesystem` (default for self-hosted local mode) preserves
  `FilesystemObjectStore` with zero cloud dependency.
- `OBJECT_STORE_BACKEND=r2` enables `EncryptedR2ObjectStore` speaking R2's S3-compatible API over
  TLS (`R2_ACCOUNT_ID` / `R2_ENDPOINT_URL`, `R2_BUCKET`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`,
  with secrets loaded via `NOVEL_ENGINE_SECRETS_DIR` or environment).
- Object keys in R2 are opaque (`<workspace_id>/<project_id>/<uuid7>`), carrying no filenames,
  story titles, or character names in keys or HTTP metadata headers.

### 3. Zero-KEK-exposure transfer between Core and the GPU microservice

When Core dispatches a generation or LoRA training job to the GPU microservice (ADR-028):

1. Core verifies workspace/project scope and mints short-lived (e.g., 15-minute) R2 presigned `GET`
   URLs for required inputs (reference images, training dataset frames, active LoRAs) and presigned
   `PUT` URLs for expected outputs (draft images, trained `.safetensors`, validation grids).
2. Over TLS inside the authenticated job payload, Core sends only the **unwrapped per-object DEK**
   and AAD context for those specific objects (or a freshly generated per-output DEK for uploads).
3. The GPU microservice streams encrypted bytes directly from/to R2, decrypting inputs in memory or
   ephemeral job scratch space and encrypting outputs before `PUT`. It **never** receives the
   master KEK or bucket-wide credentials.
4. On completion, Core verifies the reported plaintext and ciphertext SHA-256 checksums against R2
   `HEAD` metadata before finalizing the `object_envelopes` row and exposing the artifact.
5. For self-hosted local setups using `OBJECT_STORE_BACKEND=filesystem`, Core exposes signed,
   single-use HTTP transfer endpoints implementing the same encrypted streaming contract so the GPU
   microservice speaks one protocol regardless of Core's storage backend.

### 4. Archive format v5 portability

`canon_archive.py` bumps to format **v5** (while continuing to restore v3 and v4 archives):

- **Always included in v5:** All v4 contents plus inline comment threads and anchored patch history
  (ADR-027), cited research notes (ADR-027), `VisualStyle` profiles, kept generated pictures, and
  `LoraAdapter` metadata + training recipes + immutable dataset manifests (referencing existing
  picture asset versions).
- **Opt-in binary LoRA weights:** `.safetensors` LoRA binaries are excluded by default (and listed
  explicitly in the archive's `omitted` manifest, matching existing draft omission rules) so regular
  project exports stay fast and compact. Passing `--include-loras` (CLI) or selecting "Include
  trained LoRA weights" (UI) bundles verified `.safetensors` files with checksums.
- Exported archive files are decrypted for the authorized owner downloading them; any temporary
  archive artifact staged in R2 is encrypted with a per-artifact DEK and removed by `make retention`.

## Alternatives considered

### Alternative A: Rely on R2 server-side encryption (SSE-R2 or SSE-C) alone

- **Benefits:** No chunked client-side framing; native presigned URLs work directly with browsers
  or stock S3 tools.
- **Why not selected:** SSE-R2 decrypts automatically for any caller holding bucket credentials or a
  leaked presigned URL. SSE-C requires passing raw encryption keys inside S3 request headers on
  every call and still exposes plaintext inside R2's request pipeline during encryption/decryption.
  Client-side AES-256-GCM envelope encryption keeps plaintext strictly inside Novel Engine Core and
  the authorized GPU job.

### Alternative B: Proxy all GPU binary transfers through Novel Engine Core HTTP endpoints

- **Benefits:** No S3/R2 dependency or presigned URL minting.
- **Why not selected:** Streaming 300 MB LoRAs and multi-image training sets through FastAPI workers
  causes memory spikes and double bandwidth costs on a small VPS or cloud container. Presigned R2
  transfers avoid Core entirely while the local HTTP fallback preserves zero-cloud self-hosting.

### Alternative C: Always bundle `.safetensors` weights in every project archive

- **Benefits:** Zero-retraining restore from a single archive file.
- **Why not selected:** A cast of 10–15 characters, locations, and styles can easily exceed 2–4 GB of
  weights, breaking routine exports and browser downloads. Making binary weights opt-in while always
  preserving exact training recipes and dataset manifests gives both fast daily exports and full
  portability when desired.

## Consequences

### Positive

- R2 never stores or inspects plaintext story pictures, datasets, LoRAs, or archives.
- Core can move freely between VPS Docker Compose and cloud containers with zero local disk state.
- `make rekey` rotates the object storage KEK in milliseconds without re-uploading objects.
- GPU microservice never holds bucket credentials or master KEKs.

### Negative

- Browsers cannot fetch encrypted R2 objects directly via public R2 URLs; image downloads stream
  through Core (or an authorized edge decrypting Worker in future) after session/permission checks—
  which is already required for tenant-scoped secrecy checks (`known_by`, project authz).
- Adds a small CPU/memory overhead for chunked AES-GCM streaming (mitigated by 4 MiB chunks and
  streaming iterators rather than buffering whole 300 MB files in RAM).

### Follow-up work

- Migration adding `object_envelopes` (added to `backend/adapters/canon_tables.py`).
- `backend/core/crypto.py`: chunked binary `encrypt_stream` / `decrypt_stream` with AAD framing.
- `backend/adapters/objects_r2.py`: `EncryptedR2ObjectStore` + presigned transfer helper.
- Extend `backend/devtools/rekey.py` and `backend/devtools/retention.py` for `object_envelopes` and
  R2 orphan cleanup.
- `canon_archive.py`: v5 export/restore with opt-in LoRA weight bundling and v3/v4 backward
  compatibility tests.

## Validation

- Unit tests for chunked AES-GCM round-trip (empty, sub-chunk, multi-chunk, 50 MB streaming),
  AAD cross-tenant tamper rejection, chunk-reorder/truncation rejection, and `rekey` DEK rewrapping.
- Contract/integration tests verifying `EncryptedR2ObjectStore` against an in-process S3/R2 fake
  and real MinIO/R2 test target: stored ciphertext never matches plaintext magic bytes (`PNG`,
  `WEBP`, `safetensors` header) and fails decryption under a different `workspace_id` or `project_id`.
- Archive v5 round-trip test verifying v3/v4 backward compatibility, default manifest-only LoRA
  export, and `--include-loras` checksum-verified restore.
