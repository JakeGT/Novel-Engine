# ADR-030: Prose-First Context Zones, Adaptive Prior-Prose Window, Spotlight Pins, Optional Beat/Focus Pass, and Repetition Check

- **Status:** Accepted
- **Date:** 2026-12-20
- **Builds on:** ADR-021, ADR-022, ADR-027, ADR-029

## Context

When drafting a scene in Novel Engine, the prose model receives story rules, character/location attributes (`CAST`), active facts (`TRUE`), epistemic boundaries (`KNOWS`, `WRONG`, `SECRETS`), the reader ledger (`READER`), earlier summaries, recent prose tails (`BEFORE`, `NEARBY`), and the scene's plan card (`SCENE`).

In practice, flat section rendering creates three recurring literary failure modes:

1. **Checklist / Bible-Echo Repetition:** Because `CAST` attributes and `TRUE` facts sit alongside scene instructions without a passive-constraint boundary, LLMs treat established character traits (a scar, a coat, a limp, a personality quirk) as a checklist to re-introduce in every scene — even when the reader was already shown them.
2. **Too-Short `BEFORE` Window vs. Lost-in-the-Middle:** A fixed `250`-word tail from the immediately preceding scene (`BEFORE_WORDS = 250`) is often too short for the model to see traits, gestures, or imagery spent a few paragraphs earlier, while blindly dumping full chapters degrades middle-of-prompt attention.
3. **Intentional Motif / Trait Reiteration vs. Unwanted Repetition:** Sometimes an author *does* want a character's trait, fact, or callback to appear in a scene (foreshadowing, physical relevance, or returning after a long absence). Pinning an item today forces it into the word budget, but does not tell the model *why* it was pinned or separate intentional on-page focus from passive continuity guardrails.
4. **Multi-pass Craft Trade-off:** Blind full-scene "polish" rewrite loops regress fiction toward generic LLM phrasing and erase author voice. By contrast, a lightweight **pre-draft Beat & Detail Focus pass** (deciding what is shown vs. kept silent) and a narrow **post-draft Repetition / Bible-Echo check pass** (producing dismissible inline notes, never silent rewrites) improve prose quality while leveraging ADR-029's cheap `check` role.

## Decision

### 1. Three-Zone Context Architecture (`scene-draft/4`)

`backend/domain/context.py` introduces `ContextZone` (`guardrails`, `reference`, `active`) and `ContextSection.SPOTLIGHT` (`"spotlight"`), ordering sections deliberately for U-shaped attention and prefix caching:

1. **Zone A — Continuity guardrails (top, high attention, prefix-cacheable):**
   `RULES`, `KNOWS`, `WRONG`, `SECRETS`
   *Contract:* Hard constraints never to contradict or leak onto the page.
2. **Zone B — Background reference (middle, passive lookup — never a checklist):**
   `CAST`, `TRUE`, `HAPPENED`, `READER`, `EARLIER`, `PICTURES`, `WRITING`, `NEARBY`
   *Contract:* Silent continuity knowledge. Do not re-describe established traits or backstory unless the scene's physical action, a new observer, or Zone C calls for it.
3. **Zone C — Active scene (bottom, highest recency attention):**
   `BEFORE`, `PLAN`, `SPOTLIGHT`, `SCENE`
   *Contract:* Continue naturally from `BEFORE`, fulfill `SCENE` beats and author `direction`, and weave in `SPOTLIGHT` details.

`render()` emits explicit zone headings (`# Continuity guardrails ...`, `# Background reference ...`, `# Active scene ...`) whenever a zone has items.

### 2. Spotlight Pins (Explicit Author Focus)

`ContextSettings` adds `spotlights: list[str]` (default empty, backward-compatible with stored `_context` JSON).

- Pinning (`pins`) continues to guarantee an item stays inside the budget in its original section.
- Spotlighting (`spotlights`) guarantees inclusion **and** promotes eligible reference items (`CAST`, `TRUE`, `HAPPENED`, `READER`, `EARLIER`, `PICTURES`, `WRITING`, `NEARBY`, `PLAN`) into `ContextSection.SPOTLIGHT` (Zone C: *"Bring into this scene"*), signaling to the prose model that the author intentionally wants that characteristic, fact, or callback surfaced on the page.
- **Safety invariant:** Items in `ContextSection.SECRETS` are **never** promoted to `SPOTLIGHT`, even if listed in `spotlights`, preserving strict POV knowledge isolation (AGENTS.md rule #4).

### 3. Adaptive, Paragraph-Snapped `BEFORE` Window & Narrative Recency Cues

- `_tail(text, max_words)` snaps cleanly to a paragraph boundary when a paragraph boundary yields at least half the target window, avoiding awkward mid-sentence entry points.
- `BEFORE` adapts to scene transitions:
  - **Continuous flow** (same POV, same parent chapter/part): up to `BEFORE_WORDS_CONTINUOUS = 800` words (capped softly by budget `max(250, allowed_budget // 3)` so small budgets are never starved).
  - **Hard cut** (POV switch or different parent chapter/part): `BEFORE_WORDS = 250` words plus the earlier scene summary.
- When `position > 0`, `CAST` entries automatically carry lightweight narrative recency cues computed from earlier scenes in reading order:
  - Never seen in earlier scenes: *(first appearance — establish naturally)*
  - Seen 1–3 scenes ago: *(seen recently — continuity only; avoid re-describing unless relevant)*
  - Seen 4+ scenes ago: *(returning after several scenes — a brief reminder is fine)*

### 4. Prose-First `scene-draft/5` & Optional Pre-Draft Beat/Focus Pass (`scene-beat-plan/1`)

- `scene-draft` is bumped to version `5` with explicit instructions separating Continuity Guardrails, Background Reference (not a checklist), and Active Scene / Spotlighted details, plus optional `beat_plan` material.
- `DraftRequest` accepts opt-in `beat_plan: bool = False`. When enabled:
  - `draft_estimate` accounts for the small planning call.
  - Before streaming prose on the `draft` role model, `StudioService` runs `scene-beat-plan/1` on the `check` role model (structured output `BeatPlan`: `opening_bridge`, `beats`, `show_details`, `keep_silent`) and injects the compact beat & detail-focus guide into `draft_messages`.
  - No automatic full-prose rewrite loop is added; the prose model still drafts once and streams live.

### 5. Optional Bible-Echo & Repetition Check Pass (`CheckPass.REPETITION`, `check-repetition/1`)

- Adds `CheckPass.REPETITION = "repetition"` to `CheckPass`, `PASS_ORDER`, and `OPTIONAL_PASSES` (keeping `DEFAULT_PASSES` and default check costs unchanged).
- Runs on the `check` role model against `CAST`, `TRUE`, `READER`, `BEFORE`, `NEARBY`, `SPOTLIGHT`, and `SCENE`.
- Flags unwarranted re-introduction of established traits/backstory and adjacent-scene phrasing/imagery echoes while explicitly respecting `SPOTLIGHT` details, first appearances, and action-relevant traits.
- Produces standard quote-anchored `CheckNotes` (dismissible inline notes; never silently rewrites prose).

## Consequences

- Authors get natural, non-repetitive prose out of the box without giving up canon continuity.
- Intentional trait reiteration is one click away (**Spotlight**) in the Scene Context dialog, with zero risk of leaking POV secrets.
- Hybrid routing (ADR-029) pays off even more: the fast/cheap `check` model handles optional pre-draft beat planning and post-draft repetition checking while the frontier `draft` model focuses purely on prose.
