# ADR-032: Real-World Research & Parallel Worldbuilding

- **Status:** Implemented (2026-12-23, Wave 3D; tested against deterministic fakes — live Nominatim/Overpass/Wikipedia/BYOK rehearsal deferred)
- **Date:** 2026-12-23
- **Backlog:** `WLD-001`
- **Builds on:** ADR-014 (review gate), ADR-017 (assistant-first experience), ADR-020 (story time & `HowLong` distances), ADR-026 (Archive v5/v6), ADR-027 (opt-in web research & `VIA_WEB` provenance), ADR-028 (visual styles & image drafts), ADR-029 (five-role model routing), ADR-031 (Wave 3 roadmap)

## Context

Fiction writers frequently anchor a story world in a real place — whether writing contemporary or historical fiction set in actual Exeter or Bristol, building a secondary-world fantasy or sci-fi parallel that preserves real geography, river topology, neighborhood tensions, and travel times under fictional names, or loosely borrowing authentic civic institutions and local texture.

Novel Engine's existing opt-in web research (`ADR-027`, `backend/services/research_service.py`) supports single-query search, SSRF-guarded `fetch_page`, saving individual `ResearchNote`s, and turning one note into a single `CreateEntityOp` proposal tagged `VIA_WEB`. It lacks:

1. **Structured geographic and encyclopedic open-data grounding** (districts, landmarks, rivers, historical eras, and real point-to-point distances that seed `HowLong` travel times without requiring paid search for basic topology).
2. **An adjustable research effort budget** spanning fast structured lookups up to multi-hop historical and public-forum local-flavor distillation (plus manual excerpt upload for login-walled sources such as Facebook groups).
3. **A Parallelism Dial and persisted Real↔Fictional Mapping Ledger** so renamed analogues stay internally consistent across follow-up drill-down research while never leaking real-world names (like `"Exeter"`) into Fictionalized Parallel drafting prompts or sending secret plot details to external web APIs.
4. **Spatial topology and visual tie-in** capturing relative coordinates for a clean vector district/route schematic and feeding researched architectural and climate cues into Wave 2's `VisualStyle` / image-draft pipeline.

## Decision

Deliver **Real-World Research & Parallel Worldbuilding (`WLD-001`)** as **Wave 3D** on top of Waves 3A–3C.

### 1. Per-Seed Parallelism Dial
Every World Research Dossier declares one explicit transformation mode:
- **`real_world` (Real-World Grounded):** keeps actual place names, districts, historical dates, and institutions; enables an optional deterministic/critic check flagging accidental geography or anachronism contradictions against saved dossier facts.
- **`fictional_parallel` (Fictionalized Parallel):** preserves real geographic layout, relative scale, travel times, and socio-historical structure while renaming and adapting entities to the author's target genre and era (e.g. 1840s gaslamp Exeter, sci-fi orbital Bristol), recorded in the persisted **Real↔Fictional Mapping Ledger**.
- **`loose_inspiration` (Loose Inspiration):** selectively adapts chosen motifs, landmarks, institutions, and cultural flavor without enforcing 1:1 geographic fidelity.

### 2. Three-Tier Effort Slider, Source Adapters & Reliability Labels
Research runs as a cost-estimated, spend-confirmed, cancellable background job governed by a **3-tier Effort Slider**:
- **`quick`:** free structured open-data adapters only — **Wikipedia/Wikidata** (history, districts, civic institutions, notable landmarks) + **OpenStreetMap / Nominatim / Overpass** (district/neighborhood topology, rivers, landmarks, coordinates, and calculated travel distances → `HowLong` travel-time assertions). Works even when no BYOK web search key is configured (still requires explicit per-story `research_enabled` opt-in and SSRF validation).
- **`standard`:** adds existing BYOK web search (`brave` / `tavily` / `exa`) + SSRF-guarded `fetch_page` across heritage archives, local journalism, blogs, and indexed public forums (such as Reddit and StackExchange).
- **`deep`:** bounded multi-hop neighborhood/era drill-down plus public forum / subreddit local-flavor distillation (slang, local rivalries, lived atmosphere, sensory street detail) under strict step/fetch/token budgets.

**Login-walled social platforms (e.g., Facebook groups):** Novel Engine never bypasses authentication or bot checks. Authors can instead attach **Manual Pasted / Uploaded Excerpts** directly to any World Dossier.

**Source reliability tiers:** Every extracted dossier item carries an explicit `reliability_tier`:
- `gazetteer` (OpenStreetMap, Nominatim, Wikidata coordinates & measured distances),
- `historical` (Wikipedia, museum/heritage archives, encyclopedic references),
- `local_lore` (public forums, Reddit threads, author-pasted excerpts — distilled into atmosphere, dialect, and culture notes rather than overriding hard geographic/distance facts unless the author explicitly promotes them).

### 3. Guided Dossier → Reviewable World Seed (Bootstrap & Iterative Drill-Down)
- **Stage 1 (Research job → Editable World Dossier):** Author picks an anchor place (e.g. `"Exeter, Devon"` or `"Bristol, UK"`), optional era/genre/focus (e.g. `"1840s docks"` or `"contemporary coastal noir"`), Parallelism Dial, and Effort tier. The bounded agent (`ModelRole.AGENT` + `ModelRole.EXTRACT`) produces a structured, cited **World Dossier** containing proposed districts/places, landmarks, factions/institutions, historical events, travel-time links (`HowLong`), cultural/atmosphere notes, normalized relative coordinates, and source citations.
- **Stage 2 (Author curation):** Author inspects citations & reliability tags, edits the Real↔Fictional mapping table (renaming/adapting entries), attaches manual excerpts, prunes unwanted items, or triggers another drill-down run targeting an existing fictionalized district (*"Research more about the docks of Lowbridge"*).
- **Stage 3 (Review-gated canon seed):** Author clicks **"Send to Review"**, converting selected dossier items into one batched canon mutation proposal (`CreateEntityOp`, `AssertFactOp`, `CreateEventOp`, etc.) tagged `VIA_WEB` with saved `ResearchNote` citations. Per `ADR-027`, `VIA_WEB` proposals always require explicit human review (or an explicit owner-approved `commit_canon` action under ADR-033) and are never auto-kept by delegation rules.

### 4. Persisted, Privacy-Guarded Real↔Fictional Mapping Ledger
- **Persistence (migration `0073_world_research_dossiers`):**
  - `world_research_dossiers`: scoped by `(workspace_id, project_id, branch_id)`, storing anchor query, parallelism mode, effort tier, era/genre brief, structured dossier JSON, status, and optional job id.
  - `world_parallel_mappings`: scoped by `(workspace_id, project_id, branch_id)`, linking `(canon_entity_id, real_world_name, real_world_kind, osm_id, wikidata_id, lat, lon, norm_x, norm_y, adaptation_notes)`.
  - Both tables are registered in `backend/adapters/canon_tables.py` and `backend/seed/tenancy.py`, covered by deletion/reset, and exported/restored in **Archive Format v6**.
- **Drafting leak guard:** In `fictional_parallel` and `loose_inspiration` modes, `world_parallel_mappings` is **strictly excluded from prose drafting and POV context assembly** (`ContextService`), preventing models from accidentally leaking real-world names (e.g. `"Exeter"`) into fictional prose.
- **Outbound web privacy guard:** When drilling down on a fictional entity, the service translates the entity back to its `real_world_name` via `world_parallel_mappings` and constructs a short, plot-free public query validated by `validate_research_query` — never sending canon secrets, character names, or manuscript prose to external APIs.

### 5. Spatial Topology & Visual Reference Seeding
- Store normalized relative coordinates (`norm_x`, `norm_y` in `[0, 1]`) derived from real lat/lon (with optional rotation/jitter for fictional parallels) plus pairwise travel-time edges (`HowLong` facts in canon).
- Render an interactive **vector/schematic district-and-route map** in the frontend (zero proprietary map tile dependencies) showing districts, landmarks, travel edges, and click-through to canon entries.
- Provide a one-click **"Seed Visual References"** action that turns researched architectural, landscape, and climate descriptors from a dossier into `VisualStyle` guidelines and canon-grounded image draft prompts through Wave 2's visual pipeline (never hotlinking or scraping copyrighted photography).

## Safety, Privacy, and Testing Invariants

- All external HTTP adapters (Wikipedia/Wikidata, OpenStreetMap/Nominatim/Overpass, BYOK search, `fetch_page`) enforce explicit per-story `research_enabled` opt-in, SSRF host/IP blocking, response byte caps, polite User-Agent/rate bounds, and timeout limits.
- All automated tests remain 100% hermetic using deterministic fake HTTP/open-data adapters and `ScriptedAIGateway`. Real-world live API calls remain an owner verification step.
- Explicit unit tests prove: (1) `fictional_parallel` real-world names never appear in `ContextService` drafting prompts; (2) drill-down outbound queries never leak canon secrets or prose; (3) `VIA_WEB` proposals from dossiers are refused by auto-delegation rules.

## Consequences

- Authors can ground stories in real cities and regions like Exeter or Bristol in minutes — preserving authentic geography, travel distances, history, and lived local texture while choosing how faithfully or imaginatively to adapt them.
- Reuses existing `ResearchNote`, `VIA_WEB` provenance, `HowLong` travel times, background jobs, `VisualStyle` drafts, and Archive v6 without creating a parallel write path around the review gate.
