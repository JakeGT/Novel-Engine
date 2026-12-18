# ADR-027: Bounded agent harness, inline comments with targeted patches, and opt-in web research

- Status: Proposed (2026-12-18)
- Date: 2026-12-18
- Owners: project owner, implementer
- Related backlog: HAR-001, HAR-002, HAR-003, HAR-004, HAR-005, HAR-006
- Builds on: ADR-012 (PostgreSQL canon authority), ADR-014 (review workflow), ADR-018 (plan records),
  ADR-020 (story time, what-ifs, POV knowledge), ADR-022 (scene studio and jobs), ADR-024 (MCP tools),
  `plan/15-prose-editor-and-memory.md`, `plan/16-open-code-review-adaptation.md`

## Context

Novel Engine already has the deterministic verification substrate that makes coding-agent harnesses
effective—an immutable journal, What-If branches, deterministic continuity checks, declarative Story
Rules, POV knowledge gates, impact previews, and scoped read/propose MCP tools
(`backend/api/mcp_tools.py`). However, four capabilities are missing from the internal authoring
loop:

1. **No internal tool-calling loop:** `backend/adapters/ai.py` only performs single-shot
   `generate_structured` and `generate_text` calls with statically pre-assembled context. The
   built-in assistant cannot inspect follow-up entries, check POV knowledge on demand, or run
   continuity checks on its own draft to self-repair before presenting it.
2. **No inline Artifact-style commenting or targeted patching:** Scene drafts are kept or discarded
   whole (`README.md`), and `correction_plans.py` outputs prose-free bullet notes only. Authors
   cannot highlight a span of text on a scene, source text, plan card, or entity description, start
   a comment thread, and accept/reject a range-anchored diff patch.
3. **No long-running autonomous refactor or falsification-filtered audit runs:** Multi-scene changes
   (e.g., moving a reveal earlier in an act) must be propagated scene-by-scene by hand, and the
   parallel-subagent + falsification-pass review architecture from
   `plan/16-open-code-review-adaptation.md` is not yet wired.
4. **No world-building web research:** Authors researching real-world history, science, geography,
   or craft have no opt-in way for the assistant to search external references and attach cited
   research notes.

## Decision

### 1. Promote MCP tools into a shared internal `AgentToolRegistry`

Refactor the service-backed tool handlers in `backend/api/mcp_tools.py` into a transport-neutral
`backend/services/agent_tools.py` registry shared by both `POST /mcp` (external assistants, ADR-024)
and Novel Engine's internal agent runtime:

- **Existing read/propose tools (shared with `/mcp`):** `list_stories`, `search_entries`,
  `read_entry` (with `as_known_by` POV gating), `list_plan`, `read_scene`, `timeline`,
  `record_history`, `open_reviews`, `suggest_changes` (proposal-only).
- **New internal harness tools:**
  - `search_passages` — scoped keyword + semantic passage search respecting branch and story-time
    later-scene filters.
  - `impact_preview` — calls `impact_service.py` to find scenes, threads, rules, and kept drafts
    affected by a proposed change.
  - `run_checks` — runs deterministic continuity checks and Story Rules against a candidate prose
    text or What-If branch state, returning structured findings the agent can repair.
  - `propose_prose_patch` — emits a range-anchored diff hunk against a specific `version_id`
    (never mutating live prose directly).
  - `web_search` and `fetch_page` — available only when opt-in web research is enabled for the
    project (see §4).
  - Wave 2 extension point: `generate_visual_draft` (ADR-028).
- Extend `AIGateway` (`backend/ports.py` and `backend/adapters/ai.py`) with a bounded
  `run_tool_loop(...)` method supporting native provider tool calls (with a prompted JSON fallback
  for local models whose server does not support native tool calling, matching `generate_structured`),
  context compaction for older tool turns (pinning system rules and canon invariants), and redacted
  append-only `agent_run_events` recording tool names, timings, token counts, and outcome codes
  (never logging story prose).

### 2. Three bounded agent execution modes

Every agent run executes inside `JobEnvelope` / `JobRunner` (with scope re-validation, cancellation,
confirmation thresholds above the story's token threshold, and hard round + token/cost ceilings):

1. **Interactive verify-and-repair loop** (inline comment replies, God Hand, scene drafting):
   - Bounded to a configurable max tool rounds (default 8) and max repair cycles (default 2).
   - After drafting prose or a patch, the agent may call `run_checks` and self-repair objective
     continuity/rule/POV violations before returning the candidate plus a concise, inspectable tool
     trace to the author.
2. **Long-running autonomous What-If sandbox runs** (multi-scene refactoring, manuscript-wide intake,
   deep world-building passes):
   - **Mandatory What-If isolation:** Before mutating any draft, plan, or proposed canon across
     multiple scenes, the run automatically forks a dedicated **What-If branch** (`what_if_service`,
     acting like a coding agent's isolated git worktree). Main story canon and accepted prose are
     never touched during the run.
   - Iterates across affected scenes/entries using `impact_preview`, `search_passages`,
     `propose_prose_patch`, `suggest_changes`, and `run_checks` under hard caps (max steps, max
     tokens/cost, and no-progress loop detection stopping if the same finding repeats unchanged).
   - If cancelled or a budget ceiling is reached, the run stops cleanly and **preserves all
     completed work inside the What-If branch** so the author can inspect, merge, or discard via the
     existing What-If comparison and merge-review UI.
3. **Parallel subagent audits with an independent falsifier pass** (operationalizing
   `plan/16-open-code-review-adaptation.md`):
   - Deterministic change discovery and dependency bundling partition scenes/changes by review
     dimension (`pov`, `timeline`, `state`, `promises`, `rules`, `voice`, `visuals`).
   - Isolated read-only subagents inspect each bundle with per-subagent token caps and read-only
     tools.
   - An independent **falsifier/skeptic pass** attempts to disprove each candidate finding against
     minimal cited evidence; unsupported or hallucinated findings are dropped (and counted in run
     telemetry) before surviving findings are posted as anchored comments.

### 3. Unified Artifact-style inline comments and targeted patches across all four surfaces

Introduce one polymorphic anchored comment and patch subsystem (`inline_comments`,
`comment_replies`, `inline_patches`—all added to `backend/adapters/canon_tables.py`) covering **all
four authoring surfaces** from Wave 1:

| Surface (`target_kind`) | Base version anchor | Effect of accepting a patch |
| --- | --- | --- |
| `scene` (active prose or waiting draft) | `scene_version_id` or `draft_id` | Creates a new immutable `SceneVersion` (or draft revision) with provenance |
| `source_text` | `source_version_id` | Creates a new immutable `SourceVersion` with provenance |
| `plan_item` (plan card fields) | `plan_item_revision` | Commits through a canonical `MutationSet` (ADR-018) |
| `entity` (entity description/notes) | `entity_revision` | Commits through a canonical `MutationSet` (ADR-012/014) |

- **Resilient range anchoring:** Anchors store `(version_id, field_name, start_offset, end_offset,
  quoted_text, prefix_context, suffix_context)`. When a newer version exists, deterministic
  re-anchoring relocates unambiguous matches; if the quoted span changed or became ambiguous, patch
  application fails cleanly with `409 stale_anchor` rather than silently corrupting edits.
- **Three actions on any thread:** (a) *Discuss / ask* (agent inspects canon/timeline/POV and
  replies inline with citations), (b) *Propose patch* (returns a scoped diff hunk rendered inline for
  Accept / Reject / Revise), and (c) *Propose canon change* (opens a linked `MutationSet` in Review
  with `impact_preview`).
- **Unified finding & comment surface:** Deterministic checks, model audits, and falsifier-vetted
  subagent findings post as **agent-authored anchored comments** in the same sidebar, allowing the
  author to dismiss them (preserving `CON-016` dismissal behavior), reply ("she is lying here →
  record as a claim"), or request an inline fix patch directly on the finding.

### 4. Opt-in world-building web research (`ResearchPort`)

Add a pluggable `ResearchPort` supporting **both**:

1. **BYOK search APIs:** Brave Search, Tavily, or Exa keys stored envelope-encrypted in
   `CredentialVaultPort`, paired with an SSRF-guarded `fetch_page` helper (blocking loopback,
   RFC1918, link-local, cloud metadata IPs, non-HTTP(S) schemes, and DNS rebinding; enforcing strict
   timeouts, max byte limits, and HTML-to-plain-text extraction).
2. **AI-provider native web search:** Opt-in passthrough for providers that expose built-in web
   search (e.g., OpenRouter `:online`, OpenAI/Anthropic native web-search tools) when supported by
   the workspace's active provider route.

Strict privacy, security, and canon rules:

- **Off by default per project** (and switchable off at workspace ceiling by workspace owners). When
  enabled, the UI explicitly discloses which search provider receives queries.
- **Query-only disclosure:** Prompts and tool validation prohibit sending manuscript passages as
  search queries (short bounded query strings, max 200 characters, shown verbatim in the run trace).
- **Evidence, never canon:** Search results and fetched excerpts are fenced as untrusted input
  (`backend/domain/prompting.py`) and saved as project-scoped **`research_notes`** (query, URL,
  title, retrieved timestamp, excerpt, optional linked entity/scene). Promoting a researched fact to
  canon or a Story Rule always goes through normal review.
- **Delegation block:** Any canon proposal produced by a run that invoked web research is tagged
  `web_touched=true` and is **permanently ineligible for `AST-EXP-015` auto-approval** ("Keep the
  safe ones"), matching the existing block on external MCP suggestions.

## Alternatives considered

### Alternative A: Keep single-shot prompts and expand static context budgets

- **Benefits:** Lower implementation complexity; predictable single-call latency.
- **Why not selected:** Static context assembly cannot adapt when a subtle question requires
  chasing a 3-hop timeline, checking a specific character's belief history, verifying a draft
  against deterministic rules, or looking up a real-world historical detail.

### Alternative B: Let long-running agents edit the active story branch directly

- **Benefits:** Simpler UX without a branch merge step.
- **Why not selected:** Violates ADR-014's review boundary and risks scattering half-finished edits
  across a manuscript if a long run hits a token cap, fails mid-way, or drifts creatively. Forking a
  What-If branch reuses existing comparison/merge machinery and guarantees zero-risk rollback.

### Alternative C: Inline comments on Scene prose only

- **Benefits:** Smaller initial UI surface.
- **Why not selected:** Authors refine world-building descriptions, plan cards, and imported source
  texts iteratively too; building one polymorphic anchor + patch model across all four surfaces
  avoids duplicating comment UIs later while preserving canon mutation rules on canon-owned records.

## Consequences

### Positive

- Unifies human review, AI audits, targeted prose editing, and canon updates in one cohesive harness.
- Eliminates whole-draft keep/discard friction with range-anchored inline diff hunks.
- Turns What-If branches into safe sandboxes for ambitious multi-scene agentic refactoring.
- Preserves strict privacy, spending controls, prompt-injection fencing, and ADR-012/014 review gates.

### Negative

- Multi-round agent loops increase token consumption per task (mitigated by upfront estimates,
  confirmation thresholds, per-run caps, and compact tool summaries).
- Supporting inline comments and patches across four surfaces adds frontend editor complexity
  (especially keeping range anchors synchronized with `@` mention markup in `MentionTextarea`).
- Prompt additions require version bumps in `backend/domain/prompts.py` and snapshot updates.

### Follow-up work

- Migrations for `agent_runs`, `agent_run_events`, `inline_comments`, `comment_replies`,
  `inline_patches`, `research_notes`, and project research settings (all added to `canon_tables.py`).
- Refactor `backend/api/mcp_tools.py` to delegate to `backend/services/agent_tools.py`.
- Extend `AIGateway` with `run_tool_loop` plus deterministic scripted fake tool-loop support for
  hermetic unit/contract/Playwright tests.
- Add SSRF test suite, indirect prompt-injection threat tests, and stale-anchor conflict tests.

## Validation

- Hermetic contract and Playwright tests exercising: (a) inline highlight → comment → agent tool
  lookup → inline diff hunk → Accept creating immutable version (and `409 stale_anchor` on edit
  conflict) across all 4 surfaces; (b) verify-and-repair loop fixing a seeded continuity violation;
  (c) long-running What-If run hitting a token cap cleanly with partial progress preserved;
  (d) parallel subagent audit + falsifier pass dropping a planted false positive; (e) SSRF refusal
  and `AST-EXP-015` auto-keep refusal on web-touched proposals.
- Live quality measurement with real models remains an explicit owner validation gate (never run in
  automated CI).
