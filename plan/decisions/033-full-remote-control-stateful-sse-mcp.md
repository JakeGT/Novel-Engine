# ADR-033: Full Remote-Control Stateful SSE MCP

- **Status:** Implemented (2026-12-23, Wave 3E, migration `0074_mcp_access_key_scopes`; verified with HTTP contract tests and a disposable PostgreSQL migration through 0074, live external MCP client SSE rehearsal deferred)
- **Date:** 2026-12-23
- **Backlog:** `MCP-001`
- **Supersedes (transport & control ceiling):** ADR-024 (while preserving ADR-024's personal access key format `nvlpat_`, constant-time hash lookup, per-request re-verification, instant revocation on access loss, and content-free usage accounting)
- **Builds on:** ADR-014 (mutation review & atomic commit), ADR-024 (access keys & `/mcp`), ADR-027 (internal `AgentToolRegistry`, comments, research), ADR-028 (visual drafts & LoRA status), ADR-029 (five-role model routing), ADR-031 (Wave 3A–3C workflows), ADR-032 (Wave 3D world research)

## Context

Under ADR-024, Novel Engine's `/mcp` endpoint exposed only 9 stateless JSON-RPC tools (8 read-only tools plus `suggest_changes`) — roughly 15–20% of the application. External assistants (Claude, ChatGPT, Cursor, Codex, and custom authoring agents) could inspect bible entries and queue canon suggestions, but could not draft or edit scenes, edit beat sheets, manage voice profiles, leave comments or prose patches, run continuity checks or deep audits, run world/web research, manage What-If branches, export manuscripts, or act as a full remote authoring copilot on the author's behalf.

Furthermore, ADR-024 deliberately postponed adopting the official `mcp` Python SDK until resources, prompts, streaming, or long-running tools were needed. Exposing multi-minute operations (Deep World Research, Multi-Pass Scene Drafting, Deep/Subagent Audits, Simulated Beta Reader, Image Drafts) requires live progress streaming and durable disconnect resilience.

## Decision

Deliver **Full Remote-Control Stateful SSE MCP (`MCP-001`)** as **Wave 3E**, expanding `/mcp` to cover full authoring workflow parity across Waves 1–3D with granular opt-in Access Key permission scopes and stateful Streamable HTTP + SSE streaming backed by Novel Engine's durable PostgreSQL job runner.

### 1. Transport, SDK Adoption & Disconnect-Resilient Streaming
- **Official `mcp` Python SDK (`uv add mcp`):** adopt the official SDK's Streamable HTTP server mounted inside the FastAPI application at `/mcp` (keeping one deployment, one dependency container, and one scope boundary).
- **Stateful Streamable HTTP + SSE progress streaming:**
  - Long-running tools stream real-time `notifications/progress` events (stage updates, progress counts, and live streaming text chunks where applicable) over SSE until completion.
  - **Durable PostgreSQL job backing:** every long-running MCP tool launches a durable Novel Engine background job (`JobService`) and immediately emits the `job_id` in its first progress event. If the client's SSE connection drops (laptop sleep, mobile switch, proxy timeout), the job keeps running safely; the client can reconnect or poll via `get_job_status` / `cancel_job` / `list_jobs`.
  - **Backwards-compatible stateless mode:** stateless single-POST JSON-RPC 2.0 requests (including ADR-024's existing clients) continue to work cleanly alongside stateful SSE sessions.
  - **DNS rebinding & auth protection retained:** browser `Origin` validation, 1 MB request cap, per-request `AccessKeyService.authenticate` re-verification (never caching revoked/demoted keys across an open session — every tool/resource invocation re-checks key status and role!), and content-free call counting remain mandatory.

### 2. Granular Opt-In Access Key Permission Scopes (migration `0074_mcp_access_key_scopes`)
Replace the single boolean `may_suggest` with explicit, additive per-key scopes (`scopes: list[AccessKeyScope]`, migrating existing keys cleanly: `may_suggest=False → ["read_only"]`, `may_suggest=True → ["read_only", "suggest_canon"]`, preserving `may_suggest` as a derived compatibility field):

| Scope | Allowed Operations | Eligibility & Max TTL |
| --- | --- | --- |
| `read_only` *(default)* | Read stories, bible, facts/beliefs (`as_known_by` POV filter), plan, scenes, beats, voices, comments, revision inbox, pacing, timeline, history, context packs, rules, checks/impact, passages, research notes, world dossiers, parallel map, beta reports, visual assets/LoRA status, jobs, and MCP Resources | Any member with `PROJECT_READ`; up to 365 days |
| `suggest_canon` | Queue canon proposals (`suggest_changes`, origin `machine`) and prose patches (`propose_prose_patch`) | Requires `PROJECT_WRITE`; up to 365 days |
| `studio_write` | Save scene draft versions, edit beat sheets, manage character voice profiles/samples, create/resolve inline comments & ripple notes, edit visual styles | Requires `PROJECT_WRITE`; up to 365 days |
| `research_and_jobs` | Run opt-in web research & World Research Dossiers, launch scene drafting / continue / voice polish / voice audition jobs, run deterministic & model checks, deep/subagent audits, beta reader runs, What-If sandbox agents, read-back extraction, and trigger canon-grounded image drafts | Requires `PROJECT_WRITE` (and story `research_enabled` for web calls; enforces workspace usage limits & hosted safety); up to 180 days |
| `manage_projects` | Create/archive stories, create/compare/merge What-If branches, generate compiled manuscript exports (returns text/download token) | Requires workspace/project editor or owner role; up to 180 days |
| `commit_canon` *(opt-in owner scope)* | Approve, edit-decision, reject, or commit canon mutation proposals (including `VIA_WEB` proposals when explicitly approved by this key) | **Workspace Owner only**; shorter **max TTL of 30 days**; requires explicit confirmation checkbox when minting key |

**Non-negotiable hard guardrails (always web-UI-only, zero MCP tools):**
- **No direct DB bypass:** even with `commit_canon`, every canon commit still executes inside PostgreSQL `MutationService.commit` through the authoritative domain validator, high-impact checks, and immutable append-only journal — recorded with explicit provenance `approved_by_key_id` and `machine_approved` marker so **every commit is 100% auditable and revertible**.
- **No workspace/security admin over MCP:** deleting workspaces, inviting/removing members or changing roles, reading or rotating provider API keys, minting/revoking access keys, changing hosted AUP/content safety settings, and raw binary uploads (LoRA training image ZIPs, archive restore files) remain strictly outside MCP.

### 3. MCP Tools, Resources, and Prompts (Full Workflow Parity)
- **Tools (shared service layer with HTTP API and internal `AgentToolRegistry`):**
  - *Existing 9 tools* retained with identical names and schemas for backwards compatibility.
  - *Read & Analysis:* `get_scene_context`, `search_passages`, `list_rules`, `run_checks`, `impact_preview`, `list_comments`, `get_revision_inbox`, `get_pacing`, `list_what_ifs`, `list_research_notes`, `get_world_dossier`, `get_parallel_map`, `get_character_voice`, `get_beat_sheet`, `list_beta_runs`, `get_beta_run`, `list_visuals_and_loras`, `list_jobs`, `get_job_status`.
  - *Studio & Authoring (`studio_write` / `suggest_canon`):* `save_scene_text`, `propose_prose_patch`, `add_inline_comment`, `resolve_inline_comment`, `upsert_beat_sheet`, `upsert_character_voice`, `manage_voice_sample`, `harvest_voice_samples`.
  - *Research, Drafting & Audits (`research_and_jobs`, SSE-streamed + durable job):* `web_research_search`, `web_research_fetch`, `save_research_note`, `run_world_research_dossier`, `seed_world_dossier_to_review`, `draft_scene` (whole or continue + optional beat_plan / polish_voices), `generate_beat_sheet`, `polish_scene_voices`, `audition_character_voice`, `run_deep_audit`, `run_subagent_audit`, `run_readback_extract`, `run_beta_reader`, `run_what_if_agent`, `generate_visual_draft`, `cancel_job`.
  - *Projects & Manuscripts (`manage_projects`):* `create_story`, `create_what_if`, `compare_what_if`, `compile_manuscript` (Markdown/LaTeX inline or signed short-lived download token for DOCX/EPUB).
  - *Canon Commit (`commit_canon`, owner-only):* `review_proposal` (approve/reject per-operation decisions), `commit_proposal`, `revert_commit`.
- **MCP Resources (read-only URIs, scope-checked per read):**
  - `novel://stories`
  - `novel://stories/{story_id}/bible`
  - `novel://stories/{story_id}/plan`
  - `novel://stories/{story_id}/manuscript`
  - `novel://stories/{story_id}/revision-inbox`
  - `novel://stories/{story_id}/dossiers/{dossier_id}`
- **MCP Prompts (reusable structured authoring templates):**
  - `bootstrap-parallel-world` (research a real city like Exeter/Bristol and build a Fictionalized Parallel dossier),
  - `draft-scene-with-voices` (inspect context + character voices + beat sheet, draft & polish),
  - `revise-chapter-pass` (walk `[TK]` markers, ripple notes, continuity checks & beta feedback).

## Safety, Privacy, and Testing Invariants

- Every tool and resource call resolves `AccessScope` from the bearer token on that call, validates workspace/project/branch ownership, and enforces scope + live role checks (`caller` can never exceed holder's *current* role even if a key was minted earlier).
- `commit_canon` is strictly refused for non-owners, expired keys, revoked keys, or keys exceeding the 30-day TTL cap; every committed mutation carries traceable `key_id` + `machine_approved` provenance in `canon_journal` and audit logs.
- Zero content logging: `access_key_uses` and structured logs record key ID, tool/resource name, scope, and outcome — never story prose, arguments, or responses.
- Contract and integration tests verify: backwards compatibility with existing ADR-024 stateless clients, SSE progress streaming + durable job recovery, scope enforcement across all 6 scopes (403/refusal on missing scope), owner-only `commit_canon` + journal provenance + revert, POV leak prevention in `read_entry` and resources, and refusal of admin/credential actions.

## Consequences

- External AI assistants (Claude Desktop, Cursor, ChatGPT, Codex, custom orchestrators) gain complete, safe, auditable remote control over Novel Engine's entire writing, research, auditing, and worldbuilding lifecycle — while authors keep exact per-key control over whether a given assistant is read-only, a studio co-author, or an owner-trusted committer with full rollback history.
- Adopting the official `mcp` SDK unblocks standard SSE progress streaming, MCP Resources, and MCP Prompts while keeping our durable PostgreSQL job runner as the source of truth for long-running work.
