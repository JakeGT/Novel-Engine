# Wave 1 implementation plan: encrypted R2 storage, agent harness, inline comments, and web research

- Status: Implemented (2026-12-18, Slices 1A–1F on `plan-agent-harness-gpu-media`). All automated unit, contract, component, and database integration tests pass against `ScriptedAIGateway`, `FakeResearchAdapter`, and local stand-ins; live-model evaluation and hosted R2 bucket rehearsal remain open owner gates.
- Governing decisions: [ADR-026](decisions/026-encrypted-r2-object-storage.md),
  [ADR-027](decisions/027-agent-harness-comments-and-research.md), ADR-012, ADR-014, ADR-018,
  ADR-020, ADR-022, ADR-024.
- Governing design docs: `15-prose-editor-and-memory.md`, `16-open-code-review-adaptation.md`,
  `19-assistant-first-experience.md`, `21-intuitive-design-rules.md`.
- Related backlog: `STR-001`, `HAR-001`, `HAR-002`, `HAR-003`, `HAR-004`, `HAR-005`, `HAR-006`.

Each slice below ends in a user-observable vertical capability with hermetic unit, contract,
component, and Playwright tests. New project-owned tables must be registered in
`backend/adapters/canon_tables.py`; Alembic revision IDs must be 32 characters or fewer; any new
or changed prompt must be registered in `backend/domain/prompts.py` with updated snapshots
(`uv run python -m tests.prompts.snapshots --update`).

---

## Slice 1A — Client-side encrypted Cloudflare R2 object store (`STR-001`, ADR-026)

Foundation needed for portable Core hosting (VPS or cloud container) and Wave 2's encrypted GPU
artifact transfers.

- [ ] **Chunked binary envelope crypto (`backend/core/crypto.py`):** add streaming/chunked
      AES-256-GCM encryption/decryption (4 MiB chunks, deterministic per-chunk nonce derived from
      random base nonce + chunk index, AAD binding `workspace_id`, `project_id`, `object_key`,
      `chunk_index`, `is_final`) and DEK rewrap helpers.
- [ ] **Migration (`0064_object_envelopes`):** add `object_envelopes` (`workspace_id`, `project_id`,
      `object_key`, `key_version`, `wrapped_dek`, `framing_version`, `chunk_size`,
      `plaintext_bytes`, `plaintext_sha256`, `ciphertext_sha256`, `created_at`); register in
      `backend/adapters/canon_tables.py`.
- [ ] **R2 adapter (`backend/adapters/objects_r2.py`):** implement `EncryptedR2ObjectStore` behind
      `ObjectStorePort` selected by `OBJECT_STORE_BACKEND=r2` (keeping `filesystem` default for
      local self-hosting); add short-lived presigned transfer descriptor minting (presigned URL +
      per-object unwrapped DEK + AAD over TLS, never exposing master KEK) plus signed local HTTP
      transfer fallback for `filesystem` mode.
- [ ] **Operational tooling:** extend `make rekey` (`backend/devtools/rekey.py`) to rewrap
      `object_envelopes` DEKs without re-uploading objects; extend `make retention` and
      `backend/devtools/media.py` for R2 orphan reconciliation; update `.env.example`,
      `backend/core/config.py`, and `/health/capabilities`.
- [ ] **Tests:** unit tests for empty/sub-chunk/multi-chunk streaming, cross-tenant AAD tamper
      rejection, chunk reorder/truncation rejection, and `rekey` round-trip; integration tests
      verifying stored ciphertext contains no plaintext magic bytes (`PNG`/`WEBP`) and rejects
      cross-project decryption.

**Acceptance:** Uploading, viewing, preparing thumbnails, and deleting pictures works identically
under `OBJECT_STORE_BACKEND=r2` and `filesystem`, with every byte in R2 encrypted client-side and
rotatable via `make rekey`.

---

## Slice 1B — Shared internal `AgentToolRegistry` and bounded tool loop (`HAR-001`, ADR-027)

Unlocks internal agentic exploration and self-verification across all downstream slices.

- [ ] **Shared tool registry (`backend/services/agent_tools.py`):** extract service-backed tool
      handlers from `backend/api/mcp_tools.py` so `POST /mcp` and the internal agent runtime call
      the exact same scope-checked functions; add internal tools: `search_passages`,
      `impact_preview`, `run_checks` (deterministic checks + Story Rules), and
      `propose_prose_patch`.
- [ ] **Tool-calling AI port (`backend/ports.py`, `backend/adapters/ai.py`):** add bounded
      `run_tool_loop(...)` supporting native provider tool calls, a prompted JSON fallback for local
      models without native tool calling, context compaction pinning system/canon invariants, hard
      max-round and token/cost ceilings, and no-progress loop detection.
- [ ] **Run ledger migration (`0065_agent_runs`):** add `agent_runs` and append-only
      `agent_run_events` (recording tool name, duration, token delta, outcome code—never story
      prose); register both in `backend/adapters/canon_tables.py`.
- [ ] **Interactive verify-and-repair mode:** wire `run_checks` self-repair into Scene Studio
      drafting (optional toggle, bounded to max 2 repair passes) and God Hand; surface a collapsible
      plain-language activity trace in the UI (*"Checked Mara's beliefs → Checked Day 4 timeline →
      Fixed 1 secret leak"*).
- [ ] **Tests:** deterministic fake tool-loop driver in `tests/`; unit/contract tests verifying
      scope enforcement, POV `as_known_by` parity, hard round/token cap stopping cleanly, zero prose
      in logs/events, and a seeded continuity violation caught and repaired before presenting a draft.

**Acceptance:** An interactive assistant call can inspect canon/timeline/POV on demand, run
deterministic checks on its own draft, fix a seeded continuity violation autonomously, and display
its redacted step trace to the author.

---

## Slice 1C — Unified inline comments and targeted patches across all four surfaces (`HAR-002`, ADR-027)

Brings Claude Artifacts-style anchored commenting and hunk-diff editing to Scenes, Source Texts,
Plan Cards, and Entity descriptions—and unifies AI/deterministic audit findings into the same panel.

- [ ] **Migration (`0066_inline_comments`):** add `inline_comments`, `comment_replies`, and
      `inline_patches` using a polymorphic anchor (`target_kind` in `scene`, `source_text`,
      `plan_item`, `entity`; `target_id`, `version_id`, `field_name`, `start_offset`, `end_offset`,
      `quoted_text`, `prefix_context`, `suffix_context`, `author_kind` human vs. agent/check,
      `finding_id` link, `status`); register in `backend/adapters/canon_tables.py`.
- [ ] **Resilient anchoring & patch engine (`backend/domain/patches.py`,
      `backend/services/comment_service.py`):** deterministic range verification, fuzzy re-anchoring
      across minor edits, `409 stale_anchor` refusal on conflicting base edits, and surface-aware
      patch application:
      - `scene` / `source_text` → creates a new immutable `SceneVersion` / `SourceVersion` (or draft
        revision) with provenance.
      - `plan_item` / `entity` → routes through a canonical `MutationSet` + commit transaction
        (preserving ADR-012/014/018).
- [ ] **HTTP API (`backend/api/v1/comments.py`):** CRUD for threads, agent reply/discuss action,
      request targeted patch action, accept/reject patch endpoints, and "promote comment to canon
      proposal" with `impact_preview`; regenerate OpenAPI snapshot (`pnpm --dir frontend run gen:api`).
- [ ] **Unify audit & check findings:** adapt deterministic checks and model audit notes to render
      as agent-authored anchored comments alongside author threads (preserving `CON-016` dismissals
      and allowing direct *"Fix this passage"* or *"Record as claim"* replies).
- [ ] **Frontend UI:** shared `InlineCommentMargin` and `PatchDiffCard` components wired into
      `StudioPage.tsx` (scenes + drafts), `TextPage.tsx` (source texts), `PlanPage.tsx` (plan
      cards), and `EntryPage.tsx` (entity descriptions), preserving `@` mention markup in
      `MentionTextarea.tsx` and WCAG keyboard/screen-reader accessibility.
- [ ] **Tests:** unit tests for anchor relocation and stale conflicts; contract tests verifying
      canon mutation routing for `plan_item`/`entity` patches and version lineage for
      `scene`/`source_text` patches; Vitest component tests and Playwright browser + axe tests
      covering highlight → comment → agent diff hunk → Accept across all four surfaces.

**Acceptance:** On any scene, source text, plan card, or entity page, an author can highlight text,
post a comment, receive either a canon-cited answer or a scoped inline diff hunk, and accept or
reject it cleanly (with stale edits safely rejected).

---

## Slice 1D — Opt-in world-building web research (`HAR-003`, ADR-027)

Adds safe, privacy-preserving external research backed by BYOK search APIs and optional AI-provider
native search.

- [ ] **Port & adapters (`backend/ports.py`, `backend/adapters/research.py`):** define
      `ResearchPort` with BYOK adapters for Brave Search, Tavily, and Exa (credentials in
      `CredentialVaultPort`), an AI-provider native web-search passthrough flag (e.g., OpenRouter
      `:online` / OpenAI / Anthropic native search when supported), and an SSRF-hardened
      `fetch_page` client (DNS resolution check blocking loopback/RFC1918/link-local/metadata IPs,
      no unsafe redirects, timeout + byte ceiling, HTML-to-plain-text extraction).
- [ ] **Migration (`0067_web_research`):** add `research_notes` (`workspace_id`, `project_id`,
      `query`, `url`, `title`, `excerpt`, `retrieved_at`, `provider`, optional `linked_record_type`/
      `linked_record_id`) and per-project/workspace opt-in research settings; register in
      `backend/adapters/canon_tables.py`.
- [ ] **Governance & privacy enforcement:** off by default; enforce query-length cap (<= 200 chars,
      no manuscript passages) visible in the run trace; fence fetched content with
      `backend/domain/prompting.py`; tag any proposal produced by a web-using run `web_touched=true`
      and enforce permanent exclusion from `AST-EXP-015` auto-approval ("Keep the safe ones").
- [ ] **API & UI:** project/workspace research toggle with explicit provider disclosure on the
      Assistant page, cited Research Notes drawer on entries/scenes, and *"Propose as story rule /
      canon fact"* action going to Review.
- [ ] **Tests:** SSRF threat tests (private IPs, IPv6 loopback, DNS rebinding, redirect to metadata
      IP, oversized body), indirect prompt-injection fencing tests, and delegation refusal test for
      `web_touched` proposals.

**Acceptance:** With web research enabled, the agent can answer real-world world-building questions
with saved, cited research notes without sending manuscript text, while SSRF and auto-keep
guardrails are enforced by automated tests.

---

## Slice 1E — Long-running autonomous What-If sandbox runs (`HAR-004`, ADR-027)

Enables multi-scene refactoring, manuscript-wide intake, and deep world-building runs safely inside
an isolated What-If branch.

- [ ] **Sandbox orchestrator (`backend/services/what_if_agent.py`):** on starting a long-running
      goal (e.g., *"Move the harbour reveal from Scene 12 to Scene 5"*), automatically forks a
      dedicated What-If branch via `what_if_service`, runs an upfront scope/impact preview + token
      estimate (requiring confirmation above threshold), and executes inside `JobRunner` with
      step-level lease renewal.
- [ ] **Checkpointing & budget safety:** persists progress per scene/step inside the What-If branch;
      stops cleanly on cancellation, token/cost cap, or no-progress detection, keeping all completed
      scene patches and canon proposals intact inside that What-If for review.
- [ ] **Review & merge UX:** link finished run directly into the existing What-If comparison and
      merge-review screens, summarizing every touched scene patch, canon mutation, and post-refactor
      continuity check result.
- [ ] **Tests:** contract & integration tests proving main-branch canon and prose are byte-identical
      before merge, mid-run cancellation/budget cap preserves partial What-If progress, and merge
      flows through normal review.

**Acceptance:** A multi-scene refactoring request executes inside a forked What-If branch under a
hard token budget, passes post-refactor checks inside the branch, and presents one reviewable
comparison before touching the main story.

---

## Slice 1F — Parallel subagent audits with falsifier pass (`HAR-005`, `HAR-006`, ADR-027)

Operationalizes [plan/16-open-code-review-adaptation.md](16-open-code-review-adaptation.md) on top
of the shared tool registry and unified inline comments.

- [ ] **Deterministic review bundler (`backend/services/review_bundles.py`):** compute changed prose
      and canon deltas, build dependency-connected `ReviewUnit` bundles by dimension (`pov`,
      `timeline`, `state`, `promises`, `rules`, `voice`, `visuals`), enforce token/size ceilings
      with coverage fallback, and expose a free pre-spend bundle preview.
- [ ] **Parallel read-only subagent runner:** run isolated dimension subagents concurrently (each
      capped by its own read-only tool allowlist and token budget) producing anchored candidate
      findings.
- [ ] **Independent falsifier/skeptic pass:** run a separate model pass tasked with disproving each
      candidate finding against minimal cited canon/prose evidence; drop refuted findings and record
      filtered counts in `agent_run_events` telemetry before posting surviving findings as inline
      comments.
- [ ] **Tests:** hermetic eval/contract tests verifying deterministic coverage, bounded subagent
      token isolation, and falsifier removal of planted false-positive findings.

**Acceptance:** Running a deep audit previews bundles before spending tokens, executes isolated
dimension subagents in parallel, filters unsupported findings via the falsifier pass, and posts
surviving evidence-backed notes directly into the inline comment sidebar.

---

## Wave 1 exit criteria

- `make check` and `make test-integration` pass with zero regressions; Playwright browser tests
  (including axe accessibility) cover the unified inline comment/patch flow across all four surfaces
  and the agent verify-and-repair / What-If sandbox loops against the local stand-in model.
- Security threat tests pass for encrypted R2 cross-tenant AAD tampering, SSRF on `fetch_page`,
  prompt injection fencing, and `web_touched` exclusion from auto-keep.
- Live real-model runs (owner verification gate) validate tool-calling quality, falsifier precision,
  and inline patch usefulness before Wave 1 is marked complete.
