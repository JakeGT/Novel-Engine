# ADR-031: Human-Writer Workflows — Character Voice Profiles, Interactive Beat & Continue Drafting, Revision Inbox, Pacing & Reverse Outline, Spoiler-Free Beta Reader, and Manuscript Reader & Multi-Format Export

- **Status:** Accepted (planned — not yet implemented)
- **Date:** 2026-12-20
- **Builds on:** ADR-017, ADR-018, ADR-020, ADR-021, ADR-022, ADR-023, ADR-026, ADR-027, ADR-029, ADR-030

## Context

Novel Engine already covers strong canon truth, story planning (`PlanItem`, `SceneIntent`, threads, arc stages, story scales, reader reveals), explainable three-zone scene context (`scene-draft/4`), background scene drafting/checking, canon extraction from prose, and deep continuity audits.

However, working novelists rely on six distinct craft workflows across the full journey from spark to finished manuscript that Novel Engine does not yet provide:

1. **Per-character voice & speech exemplars:** Story-level voice notes (`studio_voice`) and `_voice_sample` guide *narrator* style, while `voice.attribute` / `speech_drift` only measure speaker drift *after* 300+ words across 3+ scenes. Flattening an ad-hoc character attribute into `CAST` does not prevent LLM dialogue homogenization (and ADR-030 intentionally treats recently seen `CAST` traits as passive background rather than active dialogue guidance). Concrete few-shot speech lines per speaking character plus a dedicated dialogue polish pass ("writers' room punch-up") dramatically outperform abstract adjectives or brittle fill-in-the-blank dialogue placeholders.
2. **Steerable scene skeletons & momentum drafting:** ADR-030's `BeatPlan` pre-pass runs invisibly inside whole-scene draft jobs. Authors cannot inspect/edit a scene's beat skeleton before spending prose tokens, nor draft incrementally ("continue / write the next beat" from their live cursor/tail) while discovering how a scene unfolds.
3. **Drafting momentum markers (`[TK]` & cross-scene ripple notes):** Authors leave inline `[TK: ...]` placeholders while drafting and log retroactive revision reminders (*"Ch. 4 changed Mara's motive — plant a clue in Ch. 2"*) without stopping flow.
4. **Book-wide pacing & reverse outline:** Authors need a zero-token bird's-eye view comparing planned scene intent/summaries against written word counts, POV distribution, dialogue/narration share, scene/sequel outcome cadence, and written summaries — plus an opt-in check for plan-vs-prose drift.
5. **Spoiler-free fresh-eyes reader feedback:** Every existing check reads canon and author notes. Because Novel Engine already models the Reader's Ledger (`readerJourney`), it can run a **strictly spoiler-blind simulated Beta Reader** walking chapters in reading order and comparing its rolling reader mental model against the author's intended reveals to catch *missed reveals* and *telegraphed twists*.
6. **Sequential manuscript reading & book compilation:** Editing one scene in isolation hides chapter flow and transitions, and authors ultimately need a compiled book file in standard publishing and typesetting formats (Markdown, DOCX, EPUB 3, Print/PDF, and LaTeX).

## Decision

Deliver these six capabilities across **three stacked waves (Wave 3A, Wave 3B, Wave 3C)**, reusing Novel Engine's existing five `ModelRole`s (`draft`, `agent`, `check`, `extract`, `vision`), job runner, inline comment/patch system, and workspace/project/branch scoping contracts.

---

### Wave 3A — Craft & Drafting (`WRT-001`, `WRT-002`)

#### 1. Per-Character Voice Profiles, Speech Samples & Dual Dialogue Polish (`WRT-001`)

- **Storage & governance (migration `0071_character_voices_and_beats`):**
  - Dedicated `character_voices` (one profile per `(workspace_id, project_id, entity_id, branch_id)` with optional `applies_from` / `applies_until` story-time windows for arc shifts) and `character_voice_samples` tables — registered in `backend/adapters/canon_tables.py`, purged on workspace/project deletion, and exported in **Archive Format v6** (backward-compatible reader for v1–v5).
  - Author edits directly on the character's page with no canon review-gate friction (mirroring `studio_voice` and `visual_styles`).
  - **Untrusted model proposal invariant:** AI-generated audition samples are stored as `status = 'proposed'` (or staged in the audition response) and **never** enter active drafting context until the author explicitly edits/keeps them (`status = 'kept'`).
  - Branch resolution mirrors LoRA/visual resolution: a What-If branch profile/sample overrides the main branch for that character; story-time windows narrow active profiles to the scene's time when present.
- **Profile schema:**
  - Speech rules (`cadence`, `vocabulary`, `contractions`, `verbal_tics`, `never_does`, free-text `notes`).
  - Curated `samples[]`: `line` (1–3 sentences), optional `register_tag` (e.g. `casual`, `under_pressure`, `lying`, `formal`, `to_authority`, or custom), optional `partner_entity_id` (how they talk to a specific person), optional `note` on why it works, `origin` (`author`, `harvested`, `audition`), optional `source_text_id`/`version_id` citation, and `pinned` flag.
- **Three population paths:**
  1. **Manual editing** directly on `EntryPage` (for `Character` entries).
  2. **Zero-token harvesting from saved scenes:** reuse `backend/domain/voice.py:attribute()` across the character's earlier/saved scenes to present spoken lines the author can pin as voice samples in one click.
  3. **AI Voice Auditions (`character-voice-audition/1`, `ModelRole.DRAFT`):** cost-estimated and confirmed when above threshold; supports both **solo situational auditions** (generate 4–6 candidate lines across chosen registers/prompts using canon bio + era without leaking secrets) and **2-character banter auditions** (short 4–6 turn exchange testing chemistry between two characters, letting the author keep standout lines for either speaker).
- **Drafting context & check integration (`scene-draft/5` → `scene-draft/6`, `scene-context` `scene-draft/5`):**
  - Introduce `ContextSection.CHARACTER_VOICES` in **Zone C (Active scene)** (kept outside Zone B's *"background reference — avoid re-describing"* suppression, because speech style applies every time a character speaks).
  - Automatically include only characters **present in the scene** (`point_of_view` and `participant`), selecting up to 3–4 kept samples per speaker (prioritizing `pinned`, partner matches, and register tags matching scene intent/beats) plus concise speech rules.
  - Explicit prompt guardrail: *match each character's cadence, syntax, and register — never copy example lines verbatim*.
  - Feed active characters' voice profiles into `CheckPass.VOICE` so out-of-character dialogue is flagged alongside narrator voice drift.
- **Dedicated Dialogue / Voice Polish Pass (`dialogue-voice-polish/1`, `ModelRole.DRAFT`):**
  - **Mode 1 (Drafting toggle):** optional `polish_voices: bool = False` on `DraftRequest`. When enabled, after drafting prose, runs a focused pass receiving **only** the completed draft + active speakers' full voice profiles (stripping world-building lore to maximize voice attention) to sharpen dialogue and close-POV interiority while preserving plot beats, canon facts, and surrounding choreography.
  - **Mode 2 (On-demand studio action):** **"Polish character voices"** button on any saved scene or waiting draft, producing surgical per-line/per-exchange **inline patch proposals** (reusing `InlinePatch` / `PatchDiffCard` accept/dismiss UX so nothing silently rewrites accepted prose).

#### 2. Persisted Editable Beat Skeleton & Incremental "Continue / Next Beat" Drafting (`WRT-002`)

- **Persisted Scene Beat Sheet (migration `0071_character_voices_and_beats`):**
  - Store an optional `scene_beat_sheets` record per `(workspace_id, project_id, branch_id, plan_id)` holding `opening_bridge`, ordered `beats[]` (each with `id`, `text`, optional `speaker_registers` hints, and `status`: `planned` | `drafted`), `show_details[]`, and `keep_silent[]`. Registered in `canon_tables.py` and exported in Archive v6.
  - Authors can generate a beat sheet via `scene-beat-plan/2` (`ModelRole.CHECK`), then edit, add, remove, reorder, or write beats from scratch before drafting.
- **Two drafting modes on `StudioPage`:**
  1. **Whole-scene draft:** uses the persisted editable Beat Sheet directly if present (falling back to the existing `beat_plan=True` ephemeral pre-pass if none is saved).
  2. **Continue / Next beat (`scene-continue/1`, `ModelRole.DRAFT`, `mode="continue"`):** drafts the next ~250–500 words (or selected upcoming beat(s)) continuing directly from the **author's live saved scene text** (passing the trailing prose of the current scene as the immediate continuation anchor in Zone C, alongside remaining un-drafted beats and `CHARACTER_VOICES`).
  - **Non-destructive invariant:** continuation drafts stream live and wait beside the author's text just like whole-scene drafts; clicking **"Append to my text"** creates a new immutable `source_texts` version combining the saved text + chosen continuation (never overwriting silently; undoable via Versions).

---

### Wave 3B — Revision, Pacing & Reader Feedback (`WRT-003`, `WRT-004`, `WRT-005`)

#### 3. Deterministic `[TK]` Parser & Unified Revision Ripple Inbox (`WRT-003`)

- **Deterministic `[TK]` scanner (`backend/domain/tk_markers.py`):**
  - Zero-token, pure-domain scanner detecting `[TK]`, `[TK: ...]`, and `[[TK: ...]]` (case-insensitive `TK`, bounded length) across all written scenes in reading order with exact `(start, end)` offsets, surrounding snippet, and scene/version metadata.
  - No extra DB table needed for `[TK]` markers; always 100% in sync with the latest saved text.
- **Cross-scene Revision Ripple Notes (migration `0072_revision_ripples_and_beta`):**
  - Extend `inline_comments` with `comment_kind` (`note` | `ripple`, default `'note'`) and optional `origin_target_kind` / `origin_target_id` so an author drafting Scene 8 can drop a Ripple Note targeting Scene 2 (or a Character) while recording *where* the change originated.
- **Unified Book-Wide Revision Inbox (`GET /api/v1/projects/{project_id}/revision-inbox`):**
  - Aggregates open `[TK]` markers, open Ripple Notes, and open Inline Comments across the working branch in reading order, with filters (`All`, `TK markers`, `Ripple notes`, `Comments`), resolve toggles, and direct jump-to-passage links into `StudioPage`.
  - Feeds a deterministic pre-flight warning into Book Export (Wave 3C) whenever unresolved `[TK]` markers remain in compiled scenes.

#### 4. Zero-Token Book Pacing & Reverse-Outline Dashboard (`WRT-004`)

- **Deterministic service (`backend/services/pacing_service.py`, `GET /api/v1/projects/{project_id}/pacing`):**
  - Computes in one fast read-only pass (reusing cached `VoiceService` measurements and `SceneSummaries`):
    - Total & per-arc/beat/scene word counts and unwritten scene counts.
    - POV character distribution (scene count, word share, and **POV gap alerts** when a recurring POV disappears for 4+ scenes).
    - Per-scene dialogue share, average sentence length, planned `SceneIntent` outcome rhythm (`yes` / `yes_but` / `no` / `no_and`), and consecutive-quiet/consecutive-action streak cues.
    - **Reverse Outline table:** side-by-side Planned Summary & Goal/Obstacle/Outcome vs. Written Scene Summary (from `scene_summaries` or deterministic opening excerpt), open `[TK]` count, and open check-finding count — with click-through to `StudioPage`.
- **Opt-in Plan-vs-Prose Drift Check (`check-plan-drift/1`, `ModelRole.CHECK`):**
  - Cost-estimated background job (or single-scene check) that compares written prose/summaries against planned `SceneIntent` and `sets_up`/`pays_off` threads, reporting where the written scene diverged from its intended turn (so the author can update either the plan or the scene).

#### 5. Spoiler-Free Simulated Beta Reader (`WRT-005`)

- **Architectural blindness invariant:**
  - The Beta Reader prompt builder **never** reads the Story Bible (`entities`, `facts`, `beliefs`, `rules`), `SECRETS`, `PlanItem.summary` / `SceneIntent`, or scenes beyond index $i$.
  - For each scene $i$ in reading order within a chosen range (arc, beat, or scene range, capped like Deep Audit with upfront token estimate + confirmation + cancellation), the model receives **only**:
    1. Its own compact rolling **Reader Mental Model** accumulated from scenes $1 \dots i-1$ (characters recognized so far, active questions/theories, emotional investment, unresolved confusions).
    2. The plain prose of scene $i$ (with `@Name` / `[[Name]]` author marks stripped).
    3. The chosen **Reader Lens** instructions.
- **Selectable Reader Lenses:**
  - Built-in lenses: `general` (*First-time reader*), `genre_fan` (*Genre & tropes reader*), `skeptic` (*Logic & plausibility skeptic*), `pacing` (*Engagement & pacing reader*), plus optional short author-defined custom lens description.
- **Persisted Beta Reports & Intent vs. Takeaway Diff (migration `0072_revision_ripples_and_beta`):**
  - Persist `beta_reader_runs` and `beta_reader_notes` (registered in `canon_tables.py`) so reports stay browsable after completion.
  - **Intent vs. Reader Takeaway check:** after the reading-order walk finishes, compare the Beta Reader's per-scene mental model and theories against the deterministic `ReaderJourney` (planned reveals & unrevealed secrets) in a final `ModelRole.CHECK` synthesis step to surface:
    - **Missed reveals:** facts marked revealed to the reader by scene $i$ that the beta reader did not register.
    - **Telegraphed twists:** secrets not yet revealed that the beta reader explicitly predicted early.
    - **Scene-by-scene engagement, clarity, emotional pull, and confusion notes** linked to passages in `StudioPage`.

---

### Wave 3C — Continuous Manuscript Reader & Multi-Format Book Export (`WRT-006`)

#### 6. Continuous Manuscript View & Book Compiler (`WRT-006`)

- **Pure-domain Manuscript Compiler (`backend/domain/manuscript.py`):**
  - Deterministic assembly of all written scenes in reading order for the active branch (respecting What-If overrides), stripping `@"Name"` / `[[Name]]` / `@Name` author marks into clean prose (preserving typography), with configurable **chapter grouping**:
    - `beats_as_chapters` (default when beats exist: `arc` → Part, `beat` → Chapter, multiple scenes within a beat separated by scene break ornament `* * *` or `#`).
    - `arcs_as_chapters` (`arc` → Chapter, scenes separated by scene breaks).
    - `scenes_as_chapters` (each scene becomes a numbered/titled Chapter).
  - Optional front matter (`title`, `subtitle`, `author_name`, `epigraph`), `[TK]` handling (`warn_and_keep` | `strip_for_preview` | `block_if_present`), and pre-flight `[TK]` report.
- **Five supported export targets (`POST /api/v1/projects/{project_id}/manuscript/export`):**
  1. **Markdown (`.md`)** — clean UTF-8 headings and horizontal rules (`* * *`).
  2. **DOCX (`.docx`)** — via `python-docx`, supporting two presets: **Clean Book Layout** (styled headings, indented paragraphs, scene breaks) and **Standard Manuscript Format** (Shunn convention: 12pt serif/Times, double-spaced, 1-inch margins, running `SURNAME / TITLE / page` header, centered `#` scene breaks).
  3. **EPUB 3 (`.epub`)** — zero-native-dependency deterministic Python `zipfile` builder (`mimetype`, `META-INF/container.xml`, `OEBPS/content.opf`, `nav.xhtml`, per-chapter XHTML5 documents, minimal book CSS).
  4. **LaTeX (`.tex`)** — deterministic `book`/`memoir`-compatible `.tex` export with full LaTeX special-character escaping (`\`, `{`, `}`, `$`, `&`, `%`, `#`, `_`, `~`, `^`), typographic quotes/dashes, `\frontmatter`/`\mainmatter`, `\part`/`\chapter`, and scene-break macros (`\scenebreak`).
  5. **Browser Print / Save as PDF** — dedicated `@media print` book stylesheet inside the Manuscript Reader page.
- **Continuous Manuscript Reader UI (`ManuscriptPage.tsx`):**
  - Distraction-free serif book view across all written scenes in reading order with collapsible chapter/scene TOC, word-count progress bar, subtle `[TK]` highlight toggles, inline margin comments / Ripple Note creation, and one-click **"Edit in Studio"** or inline quick-edit per scene (saving back to the individual scene's immutable `source_texts` version).
  - Export drawer/modal exposing format selection, chapter-grouping rule, front matter fields, live `[TK]` pre-flight warning banner, and direct download.

---

## Archive & Portability Impact

- Bump `canon_archive` to **Archive Format v6** (in Wave 3A, extended in Wave 3B) to export and restore `character_voices`, `character_voice_samples`, and `scene_beat_sheets` alongside v5's comments, research notes, visual styles, and LoRA manifests, while preserving full backward-compatible import of v1–v5 archives.
- Ephemeral/derived run logs (`beta_reader_runs` / `beta_reader_notes`) follow the same policy as `audit_notices` and `consistency_runs` (project-scoped, purged on delete, optional or omitted from minimal canon backups).

## Safety, Privacy, and Routing Invariants

- Every new table carries `workspace_id` and `project_id` scope, is registered in `backend/adapters/canon_tables.py`, and is covered by workspace/project purge and `clear_tenancy`.
- All model calls go through `resolve_provider(..., role=...)` using existing `ModelRole`s (`DRAFT` for voice auditions, dialogue polish, and incremental continuation; `CHECK` for beat planning, plan-drift checks, and spoiler-free beta reading), respecting hosted AUP, content safety, usage limits, send previews, and spend confirmation thresholds.
- The Beta Reader strictly enforces spoiler blindness in domain code (unit-tested with explicit leakage assertions verifying zero secrets, zero unshown canon facts, and zero future scenes reach the prompt).
- No AI feature silently overwrites accepted prose or canon: auditions stay staged until kept, dialogue polish proposes diffs or waiting drafts, continuations wait to be appended as a new version, and beta notes are read-only feedback.

## Consequences

- Novel Engine covers the complete human-novelist lifecycle — from premise and character voice discovery through steerable beat-by-beat drafting, momentum `[TK]`/ripple tracking, pacing diagnostics, spoiler-free beta reading, and multi-format manuscript compilation (including print-ready DOCX, EPUB 3, and LaTeX).
- Stacking delivery across three waves (3A → 3B → 3C) keeps each PR small, independently verifiable, and immediately usable on top of PR #7.
