# Wave 3 implementation plan: human-writer workflows, real-world parallel worldbuilding & full stateful MCP

- Status: Accepted (in progress — 2026-12-23).
- Governing decisions: [ADR-031](decisions/031-human-writer-workflows-voice-beats-revision-beta-manuscript.md) (Waves 3A–3C), [ADR-032](decisions/032-real-world-research-parallel-worldbuilding.md) (Wave 3D), [ADR-033](decisions/033-full-remote-control-stateful-sse-mcp.md) (Wave 3E).
- Related decisions: ADR-014, ADR-017, ADR-018, ADR-020, ADR-021, ADR-022, ADR-023, ADR-024, ADR-026, ADR-027, ADR-028, ADR-029, ADR-030.
- Related backlog: `WRT-001`, `WRT-002`, `WRT-003`, `WRT-004`, `WRT-005`, `WRT-006`, `WLD-001`, `MCP-001`.
- Delivery strategy: five stacked PRs on top of PR #7 (`chore/cleanup-hardening-and-optimizations`): **Wave 3A → Wave 3B → Wave 3C → Wave 3D → Wave 3E**.

All automated tests (`make check`, `make test-integration`) stay 100% hermetic using `ScriptedAIGateway` and deterministic compilers/parsers. Live-model prose/voice/beta quality measurements remain owner verification gates.

---

## Wave 3A — Character Voice Profiles, Dialogue Polish & Interactive Beat / Continue Drafting

### Slice 3A-1 — Character voice domain, storage, migration, and Archive v6 (`WRT-001`)

- [x] **Domain (`backend/domain/character_voice.py`):**
      - Define `CharacterVoiceProfile` (`speech_rules`: cadence, vocabulary, contractions, verbal_tics, never_does, notes; `branch_id`, optional `applies_from`/`applies_until` story-time bounds) and `CharacterVoiceSample` (`line`, `register_tag`, `partner_entity_id`, `note`, `origin`: `author|harvested|audition`, `status`: `proposed|kept|discarded`, `pinned`, optional `source_text_id`/`version_id`).
      - Pure selector `select_samples_for_scene(...)` ranking kept samples for active scene speakers (branch override > main, active at scene time, pinned + partner match + register match, capped at 3–4 samples per speaker).
- [x] **Migration (`0071_character_voices_and_beats`):**
      - Add `character_voices`, `character_voice_samples`, and `scene_beat_sheets` tables (all scoped by `workspace_id`, `project_id`, `branch_id`).
      - Register all three tables in `backend/adapters/canon_tables.py` and `backend/seed/tenancy.py` so purge/deletion/reset cover them completely.
- [x] **Store & service (`backend/adapters/character_voice_store.py`, `backend/services/character_voice_service.py`):**
      - In-memory and PostgreSQL stores behind a clean port protocol.
      - Direct author CRUD for voice profiles and samples (`PROJECT_WRITE`), with What-If branch inheritance and story-time filtering.
      - **Zero-token scene harvesting:** reuse `backend/domain/voice.py:attribute()` across the character's saved scenes to list attributable dialogue lines and pin chosen lines into `character_voice_samples` (`origin="harvested"`, `status="kept"`).
      - **AI Voice Auditions (`character-voice-audition/1`, `ModelRole.DRAFT`):** register prompt in `backend/domain/prompts.py` + snapshots. Supports solo situational auditions (4–6 candidate lines for chosen registers/prompts) and 2-character banter auditions (4–6 turn exchange returning attributable candidate lines for either speaker). Candidates are saved/returned as `proposed` and never enter drafting context until kept. Enforces send preview, spend confirmation, usage limits, and hosted safety.
- [x] **Archive v6 (`backend/services/archive_v5.py` → v6 support):**
      - Export and restore `character_voices`, `character_voice_samples` (kept), and `scene_beat_sheets`, retaining full v1–v5 import compatibility.
- [x] **API (`backend/api/v1/character_voices.py`):**
      - `GET /projects/{project_id}/entities/{entity_id}/voice` (GET — no CSRF write scope)
      - `PUT /projects/{project_id}/entities/{entity_id}/voice`
      - `POST /projects/{project_id}/entities/{entity_id}/voice/samples`
      - `PATCH` / `DELETE /projects/{project_id}/voice-samples/{sample_id}`
      - `GET /projects/{project_id}/entities/{entity_id}/voice/harvest` (zero-token scene lines)
      - `POST /projects/{project_id}/entities/{entity_id}/voice/audition/estimate` & `/audition` (solo or 2-character banter)

### Slice 3A-2 — Voice context injection, `CheckPass.VOICE`, and Dual Dialogue Polish Pass (`WRT-001`)

- [x] **Context assembly (`backend/domain/context.py`, `backend/services/context_service.py`):**
      - Add `ContextSection.CHARACTER_VOICES` in **Zone C (`ContextZone.ACTIVE`)**, bumping context policy to `scene-draft/5` and updating retrieval baseline if needed.
      - Emit compact voice blocks ONLY for characters present in the scene (`point_of_view` + `participant`), never suppressed by Zone B's recency cues.
      - Update `scene-draft/6` prompt in `backend/domain/prompts.py` with explicit anti-verbatim-copying rule (*match cadence, syntax, and register; never reuse sample lines verbatim*).
- [x] **Voice checking (`backend/domain/check_passes.py`, `backend/services/scene_checks.py`):**
      - Include `ContextSection.CHARACTER_VOICES` in `PASS_SECTIONS[CheckPass.VOICE]` so `check-voice` catches out-of-character dialogue against curated voice profiles.
- [x] **Dialogue / Voice Polish Pass (`dialogue-voice-polish/1`, `dialogue-voice-polish-patches/1`, `ModelRole.DRAFT`):**
      - **Mode 1 (Drafting toggle):** add optional `polish_voices: bool = False` to `DraftRequest` and `draft_estimate`. Runs focused pass on drafted prose + active speakers' full voice profiles (stripping world-building lore) while preserving plot beats and canon facts.
      - **Mode 2 (On-demand studio action):** `POST /projects/{project_id}/plan/{plan_id}/studio/polish-voices` (and `/estimate`) creating surgical per-line/exchange `InlinePatch` proposals attached to an assistant thread so the author accepts or dismisses each line cleanly.

### Slice 3A-3 — Persisted Editable Beat Sheet & Incremental "Continue / Next Beat" Drafting (`WRT-002`)

- [x] **Beat sheet store & service (`backend/services/beat_sheet_service.py`, `studio_service.py`):**
      - CRUD for per-scene `SceneBeatSheet` (`opening_bridge`, ordered `beats[]` with optional `speaker_registers` and `status`: `planned|drafted`, `show_details[]`, `keep_silent[]`).
      - `POST /projects/{project_id}/plan/{plan_id}/studio/beat-sheet/generate` (`scene-beat-plan/2`, `ModelRole.CHECK`) returning a draft beat sheet the author can edit/reorder/save before drafting.
      - `GET` / `PUT` / `DELETE /projects/{project_id}/plan/{plan_id}/studio/beat-sheet`.
- [x] **Incremental "Continue / Next Beat" drafting (`scene-continue/1`, `ModelRole.DRAFT`):**
      - Extend `DraftRequest` with `mode: Literal["whole", "continue"] = "whole"` and optional `target_beat_ids: list[str]`.
      - In `continue` mode, pass the current saved scene's trailing paragraphs as the live continuation anchor in Zone C alongside remaining planned beats and `CHARACTER_VOICES`, streaming ~250–500 words (or requested length) as a waiting continuation draft (`draft.draft_mode == "continue"`).
      - Keeping a continuation draft appends cleanly (`saved + "\n\n" + draft.content`) as a new immutable `source_texts` version (with optimistic concurrency check on `base_version_id`) and marks targeted beats `drafted`.
- [x] **Frontend (`CharacterVoicePanel.tsx`, `EntryPage.tsx`, `BeatSheetPanel.tsx`, `StudioPage.tsx`, `StudioWork.tsx`):**
      - Add Character Voice section on `EntryPage` (for `Character` entries) with voice rules editor, curated sample list, "Harvest from my scenes" picker, and "Audition voice" (solo + 2-character banter) drawer with per-line Keep/Discard.
      - Add collapsible **Scene Beat Sheet** editor in `StudioPage` (generate, edit, add/remove, reorder, toggle planned/drafted).
      - Update `DraftForm` with **Whole scene** vs. **Continue / Next beat** mode toggle, `"Polish character dialogue voices"` toggle, and **"Polish character voices"** surgical-diff button in the studio sidebar.
      - Sync OpenAPI snapshot & `frontend/src/api/schema.ts`.
- [x] **Tests & Gates (Wave 3A):**
      - Unit tests: sample selection (branch/time/register/pinned), zero-token harvest attribution, beat sheet ordering, continuation append versioning, anti-secret leakage in auditions.
      - Prompt snapshot tests for `character-voice-audition/1`, `scene-draft/6`, `scene-beat-plan/2`, `scene-continue/1`, `dialogue-voice-polish/1`, `dialogue-voice-polish-patches/1`.
      - Contract, PostgreSQL migration (`0071`), Archive v6 round-trip, and Vitest + accessibility tests.

**Wave 3A Acceptance:** Authors can build character voice sheets via manual entry, scene harvesting, or solo/banter auditions; see compact speech samples in Scene Context; steer persisted scene beat sheets; draft whole scenes or appendable next-beat continuations; and run dialogue polish both as a drafting toggle and as surgical per-line diffs.

---

## Wave 3B — Revision Inbox, Book Pacing & Reverse Outline, and Spoiler-Free Beta Reader

### Slice 3B-1 — `[TK]` Marker Scanner & Unified Revision Ripple Inbox (`WRT-003`)

- [x] **Domain (`backend/domain/tk_markers.py`):**
      - Pure deterministic parser matching `[TK]`, `[TK: note]`, and `[[TK: note]]` with exact `(start, end)` offsets, normalized note text, and surrounding context snippet.
- [x] **Migration (`0072_revision_ripples_and_beta`):**
      - Extend `inline_comments` with `comment_kind TEXT NOT NULL DEFAULT 'note' CHECK (comment_kind IN ('note', 'ripple'))`, `origin_target_kind TEXT`, and `origin_target_id TEXT`.
      - Add `beta_reader_runs` and `beta_reader_notes` tables; register new tables in `backend/adapters/canon_tables.py` and `backend/seed/tenancy.py`.
- [x] **API & Service (`backend/services/revision_inbox.py`, `backend/api/v1/revision_inbox.py`):**
      - `GET /projects/{project_id}/revision-inbox` returning unified reading-order items (`tk_markers`, `ripple_notes`, `open_comments`) with counts and studio jump offsets.
      - Allow creating a `ripple` comment targeting any scene/plan item/entity while tagging `origin_target_kind`/`origin_target_id` from the current scene.
- [x] **Frontend (`RevisionInboxPage.tsx` + quick "Drop ripple note" action in `StudioPage.tsx`):**
      - Filterable book-wide Revision Inbox (`All`, `[TK]`, `Ripples`, `Comments`) with jump-to-passage links and resolve toggles.

### Slice 3B-2 — Deterministic Book Pacing & Reverse-Outline View + Opt-in Plan-vs-Prose Drift (`WRT-004`)

- [x] **Domain & Service (`backend/domain/pacing.py`, `backend/services/pacing_service.py`):**
      - Zero-token aggregation over reading-order scenes: scene/beat/arc word counts, POV distribution & gap warnings (4+ consecutive scenes missing a recurring POV), dialogue share, sentence-length mean, `SceneIntent` outcome sequence, consecutive-quiet/action streak detection, Planned Summary vs. Written Summary side-by-side, `[TK]` count, and open check count.
      - Optional `check-plan-drift/1` (`ModelRole.CHECK`) job comparing written scenes against their planned `SceneIntent` and thread steps (`sets_up`/`advances`/`pays_off`), surfacing drift notes without rewriting prose.
- [x] **API (`backend/api/v1/pacing.py`):**
      - `GET /projects/{project_id}/pacing` (deterministic, zero-token)
      - `POST /projects/{project_id}/pacing/plan-drift/estimate` & `/plan-drift` (opt-in model job)
- [x] **Frontend (`PacingPage.tsx`):**
      - Visual summary cards (total words, POV balance bars & gap alerts, dialogue/narration split) + interactive Reverse-Outline table comparing Plan vs. Written Reality with direct Studio links and opt-in "Check plan vs. prose drift" trigger.

### Slice 3B-3 — Spoiler-Free Simulated Beta Reader (`WRT-005`)

- [x] **Domain & Prompt (`backend/domain/beta_reader.py`, `backend/domain/prompts.py`):**
      - Define built-in lenses (`general`, `genre_fan`, `skeptic`, `pacing`) + custom lens text (length-bounded).
      - Define strict `BetaSceneInput` containing **only** stripped plain prose for scene $i$ and the Beta Reader's own rolling `ReaderMentalModel` from scenes $1 \dots i-1$ (never canon facts, secrets, beliefs, rules, plan summaries, or scenes $> i$).
      - Prompts: `beta-reader-scene/1` (per-scene reading-order response + updated rolling mental model, `ModelRole.CHECK`) and `beta-reader-takeaway/1` (post-run Intent vs. Reader Takeaway comparison against `ReaderJourney` reveals & unrevealed secrets, `ModelRole.CHECK`).
- [x] **Service & Store (`backend/adapters/beta_reader_store.py`, `backend/services/beta_reader_service.py`, `backend/api/v1/beta_reader.py`):**
      - Cost-estimated, spend-confirmed, cancellable background job (capped at 60 written scenes like Deep Audit; partial results preserved on cancel/failure).
      - Endpoints: `POST /projects/{project_id}/beta-reader/estimate`, `POST /projects/{project_id}/beta-reader/runs`, `GET /projects/{project_id}/beta-reader/runs`, `GET /projects/{project_id}/beta-reader/runs/{run_id}` (GETs without CSRF write scope).
- [x] **Frontend (`BetaReaderPage.tsx` + launch trigger on `PlanPage.tsx` / `AuditPage.tsx`):**
      - Scope picker (whole book, arc, beat, or scene range), lens selector, upfront token estimate, live job progress, persisted report view showing **Missed Reveals**, **Telegraphed Twists**, rolling mental-model evolution, and scene-by-scene reaction notes linked to `StudioPage`.
- [x] **Tests & Gates (Wave 3B):**
      - Explicit **spoiler-blindness unit & contract tests** proving secrets, unshown canon facts, plan notes, and future scenes never appear in any `beta-reader-scene/1` prompt payload.
      - Unit/contract tests for `[TK]` offsets, Ripple Note cross-links, deterministic pacing & POV gap detection, migration `0072` downgrade/upgrade, prompt snapshots, and Vitest + accessibility tests.

**Wave 3B Acceptance:** Authors have a live book-wide `[TK]` & Ripple Inbox, a zero-token Book Pacing & Reverse-Outline view with optional plan-drift checks, and a persisted, architecturally spoiler-free Simulated Beta Reader that detects missed reveals and telegraphed twists.

---

## Wave 3C — Continuous Manuscript Reader & Multi-Format Book Export (`WRT-006`)

### Slice 3C-1 — Deterministic Manuscript Compiler & Five Export Formats (`WRT-006`)

- [x] **Dependency:** add `python-docx` via `uv add python-docx` (refreshing `uv.lock`) for DOCX generation; keep Markdown, EPUB 3 (`zipfile`), and LaTeX pure stdlib Python.
- [x] **Domain (`backend/domain/manuscript.py`):**
      - Pure `CompiledManuscript` builder taking reading-order plan items + saved scene texts on the active branch:
        - Strips `@"Name"`, `[[Name]]`, and `@Name` marks cleanly to plain prose.
        - Configurable chapter grouping: `beats_as_chapters` (default when beats exist), `arcs_as_chapters`, or `scenes_as_chapters`.
        - Pre-flight `[TK]` scan + `tk_mode` (`keep` | `strip` | `refuse_if_present`).
        - Optional front matter (`title`, `subtitle`, `author_name`, `epigraph`) and scene break ornament (`* * *`, `#`, blank).
      - Pure exporters:
        - `export_markdown(manuscript) -> bytes`
        - `export_docx(manuscript, preset="clean" | "shunn") -> bytes` (clean reader layout + Standard Manuscript Format: 12pt Times New Roman, double-spaced, 1-inch margins, running `SURNAME / TITLE / page` header, centered `#` breaks)
        - `export_epub(manuscript) -> bytes` (valid EPUB 3 ZIP with `mimetype` uncompressed first, `META-INF/container.xml`, `OEBPS/content.opf`, `OEBPS/nav.xhtml`, chapter XHTML5 files, and clean CSS)
        - `export_latex(manuscript, document_class="book" | "memoir") -> bytes` (full LaTeX escaping of special characters, typographic quotes/dashes, `\frontmatter`/`\mainmatter`, `\part`/`\chapter`, `\scenebreak` macro)
- [x] **Service & API (`backend/services/manuscript_service.py`, `backend/api/v1/manuscript.py`):**
      - `GET /projects/{project_id}/manuscript` — returns structured compiled scenes/chapters, TOC, word counts, and live `[TK]` markers for the active branch.
      - `POST /projects/{project_id}/manuscript/export` — streams the selected format (`markdown`, `docx`, `docx_manuscript`, `epub`, `latex`) with safe `Content-Disposition` filename sanitization and `application/octet-stream` / format MIME headers.

### Slice 3C-2 — Continuous Manuscript Reader & Export UI (`WRT-006`)

- [x] **Frontend (`ManuscriptPage.tsx` + `app.css` `@media print` book styles):**
      - Distraction-free serif reading view across all written scenes in reading order with collapsible Part/Chapter/Scene TOC, reading progress & word count, optional `[TK]` highlighting toggle, inline margin comments / Ripple Note creation, and per-scene **"Open in Studio"** / quick-edit controls.
      - Export modal/drawer with format selector (`Markdown`, `DOCX — Clean`, `DOCX — Standard Manuscript`, `EPUB 3`, `LaTeX (.tex)`, `Print / Save PDF`), chapter grouping rule, front matter fields, and live `[TK]` pre-flight warning banner.
      - Progressive disclosure menu entry in `ProjectLayout.tsx` + `lib/levels.ts` (shown automatically once at least 1 scene has saved prose).
- [x] **Tests & Gates (Wave 3C):**
      - Unit tests verifying mark stripping, all 3 chapter-grouping modes, `[TK]` pre-flight refuse/strip/keep modes, DOCX XML structure (`python-docx` round-trip readback), EPUB 3 ZIP structure (`mimetype` uncompressed first, valid XML in OPF/nav/chapters), and LaTeX special-character escaping (`$ % & _ # { } ~ ^ \`).
      - Contract tests (`GET /manuscript` without CSRF, `POST /manuscript/export` for all 5 formats, What-If branch isolation, workspace/project authz).
      - Frontend Vitest + accessibility tests + bundle check (`ManuscriptPage` lazy-loaded, zero >500 kB chunks).

**Wave 3C Acceptance:** Authors can read their entire book seamlessly in reading order, drop inline comments or ripple notes while reading, print cleanly to PDF, and export publication/typesetting-ready Markdown, DOCX (Clean & Standard Manuscript Format), EPUB 3, and LaTeX files with automatic `@`/`[[ ]]` mark stripping and `[TK]` pre-flight warnings.

---

## Wave 3D — Real-World Research & Parallel Worldbuilding (`WLD-001`, ADR-032)

### Slice 3D-1 — Open-Data & Multi-Source Research Adapters + Effort Slider (`WLD-001`)

- [x] **Domain (`backend/domain/world_research.py`):**
      - Define `ParallelismMode` (`real_world`, `fictional_parallel`, `loose_inspiration`), `ResearchEffort` (`quick`, `standard`, `deep`), `SourceReliabilityTier` (`gazetteer`, `historical`, `local_lore`), `WorldDossier`, `DossierPlace`, `DossierFaction`, `DossierEvent`, `DossierDistance`, `DossierCultureNote`, `DossierCitation`, and `WorldParallelMapping` (`canon_entity_id`, `real_world_name`, `real_world_kind`, `osm_id`, `wikidata_id`, `lat`, `lon`, `norm_x`, `norm_y`, `adaptation_notes`).
      - Pure coordinate normalization (`normalize_coordinates` with optional deterministic rotation/jitter for `fictional_parallel`) and haversine/travel-time estimator (`estimate_travel_duration` for walking, coach, rail, car) seeding `HowLong` canon assertions.
      - Pure privacy guard verifying drill-down queries translate fictional entity names back to `real_world_name` while stripping canon secrets and passing `validate_research_query`.
- [x] **Adapters (`backend/adapters/world_open_data.py`):**
      - Hermetic-fakeable `WorldOpenDataPort` implementing SSRF-guarded, byte-capped, polite-UA adapters for **Wikipedia / Wikidata** (city/district history, civic institutions, landmarks) and **OpenStreetMap Nominatim / Overpass** (neighborhood topology, rivers, landmarks, coordinates).
      - Effort-tier orchestration: `quick` (open data only), `standard` (+ BYOK web search over heritage archives, local news, blogs & indexed public forums), `deep` (+ multi-hop neighborhood/era drill-down + public forum/subreddit local-flavor distillation), plus manual pasted/uploaded excerpt intake for login-walled sources (e.g., Facebook groups).
- [x] **Migration (`0073_world_research_dossiers`):**
      - Add `world_research_dossiers` and `world_parallel_mappings` tables (scoped by `workspace_id`, `project_id`, `branch_id`).
      - Register both tables in `backend/adapters/canon_tables.py` and `backend/seed/tenancy.py`, and extend **Archive Format v6** to export/restore both tables cleanly.

### Slice 3D-2 — Guided Dossier Builder, `VIA_WEB` Seed, Mapping Ledger & Visual Tie-In (`WLD-001`)

- [x] **Prompts (`backend/domain/prompts.py` + snapshots):**
      - Register `world-research-dossier/1` (`ModelRole.AGENT`/`ModelRole.EXTRACT`) for structured dossier synthesis & genre/era parallelization, and `world-research-anachronism/1` (`ModelRole.CHECK`) for optional `real_world` geography/anachronism checks.
- [x] **Service & API (`backend/services/world_research_service.py`, `backend/api/v1/world_research.py`):**
      - Cost-estimated, spend-confirmed, cancellable background job running `quick`/`standard`/`deep` world research for initial bootstrap OR drill-down on an existing mapped fictional entity.
      - Endpoints: `POST /projects/{project_id}/world-research/estimate`, `POST /projects/{project_id}/world-research/dossiers` (start job), `GET /projects/{project_id}/world-research/dossiers`, `GET` / `PATCH` / `DELETE /projects/{project_id}/world-research/dossiers/{dossier_id}` (edit Real↔Fictional mappings, prune items, attach manual excerpts), `POST /projects/{project_id}/world-research/dossiers/{dossier_id}/seed-review` (emits batched `VIA_WEB` review proposal + `ResearchNote`s + `world_parallel_mappings`), `POST /projects/{project_id}/world-research/dossiers/{dossier_id}/seed-visuals` (creates `VisualStyle` cues & canon-grounded image draft prompts), and `GET /projects/{project_id}/world-research/parallel-map`.
      - Enforce strict drafting leak guard: `ContextService` excludes `world_parallel_mappings` in `fictional_parallel` and `loose_inspiration` modes.
- [x] **Frontend (`WorldResearchPage.tsx` + schematic SVG district/route map):**
      - Guided Parallel World Builder UI with anchor search, era/genre brief, Parallelism Dial, 3-tier Effort Slider, manual excerpt paste drawer, cited Dossier editor (grouped by reliability tier), interactive vector schematic map of districts & `HowLong` routes, **"Send to Review"**, and **"Seed Visual References"**.
- [x] **Tests & Gates (Wave 3D):**
      - Unit, contract, migration `0073`, Archive v6 round-trip, prompt snapshot, and Vitest + accessibility tests, including explicit privacy/leak tests proving real-world names stay out of `fictional_parallel` drafting context, drill-down queries never leak canon secrets, and `VIA_WEB` proposals never auto-commit under delegation.

**Wave 3D Acceptance:** Authors can research a real place (such as Exeter or Bristol) with a 3-tier Effort Slider across open data, web/public forums, and pasted excerpts, curate a cited World Dossier with a Parallelism Dial, inspect a schematic district/route map, seed `VisualStyle` references, and send a `VIA_WEB` review-gated world batch to canon backed by a leak-proof Real↔Fictional Mapping Ledger.

---

## Wave 3E — Full Remote-Control Stateful SSE MCP (`MCP-001`, ADR-033)

### Slice 3E-1 — Granular Access Key Scopes & `commit_canon` Provenance (`MCP-001`)

- [x] **Migration (`0074_mcp_access_key_scopes`):**
      - Add `scopes JSONB` to `access_keys` with clean data migration (`may_suggest=false → ['read_only']`, `may_suggest=true → ['read_only', 'suggest_canon']`).
      - Extend review decision audit metadata to record `machine_approved` and `approved_by_key_id` when a proposal is approved/committed via `commit_canon`.
- [x] **Domain & Service (`backend/domain/access_keys.py`, `backend/services/access_key_service.py`, `backend/services/mutation_service.py`):**
      - Define `AccessKeyScope` enum (`read_only`, `suggest_canon`, `studio_write`, `research_and_jobs`, `manage_projects`, `commit_canon`) with per-scope eligibility and max TTL (`commit_canon` owner-only, max 30 days; `research_and_jobs`/`manage_projects` max 180 days; others 365 days).
      - Per-request scope + live role enforcement (`caller` never exceeds holder's current role).
      - Route `commit_canon` through `MutationService` + authoritative validator + immutable journal (100% revertible, zero direct DB bypass, zero workspace/credential admin over MCP).

### Slice 3E-2 — Official `mcp` SDK Stateful SSE Transport, Full Tool Parity, Resources & Prompts (`MCP-001`)

- [x] **Dependency:** add `mcp` via `uv add mcp` (refreshing `uv.lock`).
- [x] **Transport (`backend/api/mcp.py`, `backend/api/mcp_server.py`):**
      - Mount stateful Streamable HTTP + SSE MCP server at `/mcp` via the official `mcp` Python SDK, streaming `notifications/progress` events for long-running jobs backed by `JobService` (emitting resumable `job_id` immediately so SSE disconnects never lose work), while keeping backwards-compatible stateless single-POST JSON-RPC support and retaining browser `Origin` validation, 1 MB cap, per-request key re-verification, and content-free call counting.
- [x] **Tools, Resources & Prompts (`backend/api/mcp_tools.py`, `backend/api/mcp_common.py`, `backend/api/mcp_tools_{read,studio,jobs,admin}.py`, `backend/api/mcp_resources.py`):**
      - Retain all 9 existing ADR-024 tools unchanged.
      - Add full workflow tool parity across canon, projects, studio/drafting/patches/comments, Wave 3A–3D workflows (voices, beats, `[TK]` inbox, pacing, beta reader, manuscript export, world research dossiers), web research, checks/audits/subagent audits, What-If branching/sandboxes, image drafts/LoRA status, jobs (`list_jobs`, `get_job_status`, `cancel_job`), and owner-only `review_proposal` / `commit_proposal` / `revert_commit`.
      - Add read-only **MCP Resources** (`novel://stories`, `bible`, `plan`, `manuscript`, `revision-inbox`, `dossiers/{id}`) and **MCP Prompts** (`bootstrap-parallel-world`, `draft-scene-with-voices`, `revise-chapter-pass`).
- [x] **Frontend (`components/AccessKeys.tsx`):**
      - Upgrade Access Key creation & management UI to expose granular scope checkboxes, explicit owner confirmation & 30-day TTL notice for `commit_canon`, and updated MCP client snippet.
- [x] **Tests & Gates (Wave 3E):**
      - Contract, unit, migration, and Vitest + accessibility tests covering backwards-compatible stateless ADR-024 clients, stateful SSE progress streaming + durable job recovery, all 6 permission scopes, owner-only `commit_canon` + journal `machine_approved` provenance + revert, POV leak filtering on tools & resources, MCP Resources/Prompts, migration `0074`, and refusal of workspace/credential admin actions.
      - Update `plan/runbooks/connected-assistants.md` and `plan/10-backlog.md`.

**Wave 3E Acceptance:** External MCP clients connect over stateful Streamable HTTP + SSE (or stateless JSON-RPC), stream live progress for durable multi-minute authoring/research/audit jobs, read scoped MCP Resources & Prompts, and exercise full workflow control up to the key's granted scopes — including auditable, revertible owner-only `commit_canon` — without ever bypassing PostgreSQL validation or exposing workspace/credential administration.
