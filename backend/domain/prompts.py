"""Every prompt the app sends to a model, in one list (SCN-003).

Each prompt has an id, a version, a plain description of what it is for, the function
that builds the messages, and (for prompts that ask for a shaped answer) the model of the
answer. Services take their version from here, so the version recorded with a model call
is always the one listed.

The wording lives next to the work that uses it; this list only points at it, by import
path, so the domain layer imports no service. ``tests/prompts`` builds every prompt from a
fixed input and compares it with a stored snapshot: changing a prompt's wording, or the
shape of the answer it asks for, fails that test until the version here is raised and the
snapshot is updated (``uv run python -m tests.prompts.snapshots --update``).

What a builder is given is the material the service has already gathered and formatted
(the story bible, the plan, the scene's context); how that material is laid out is tested
with the code that gathers it, not here. The provider check in
``backend.devtools.diagnostics`` carries no story and asks for one word, so it is not
listed.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from backend.domain.ai_routing import ModelRole

Messages = list[dict[str, str]]


@dataclass(frozen=True)
class PromptSpec:
    id: str
    version: int
    purpose: str
    # "module:function" building the messages exactly as they are sent.
    builder: str
    # "module:Class" of the answer asked for; None when the answer is prose.
    output: str | None = None
    # Which task role this prompt belongs to for hybrid model routing (ADR-029).
    role: ModelRole = ModelRole.EXTRACT

    @property
    def version_id(self) -> str:
        """How the version is recorded with a model call, e.g. ``scene-draft/2``."""
        return f"{self.id}/{self.version}"

    def build(self) -> Callable[..., Messages]:
        built: Callable[..., Messages] = _resolve(self.builder)
        return built

    def output_model(self) -> Any | None:
        return _resolve(self.output) if self.output else None


def _resolve(path: str) -> Any:
    module, _, name = path.partition(":")
    return getattr(importlib.import_module(module), name)


_S = "backend.services."

_SPECS = (
    PromptSpec(
        "character-questions",
        2,
        "Questions for the author about one character in the story bible.",
        _S + "canon_character_workflow:character_questions_messages",
        _S + "canon_character_workflow:CharacterQuestionSheet",
        role=ModelRole.EXTRACT,
    ),
    PromptSpec(
        "character-proposal",
        1,
        "The author's answers about a character, turned into changes to review.",
        _S + "canon_character_workflow:character_proposal_messages",
        _S + "canon_character_workflow:CharacterProposal",
        role=ModelRole.EXTRACT,
    ),
    PromptSpec(
        "creation-questions",
        1,
        "Questions about something the author wants to add to the story bible.",
        _S + "canon_creation_workflow:creation_questions_messages",
        _S + "canon_character_workflow:CharacterQuestionSheet",
        role=ModelRole.EXTRACT,
    ),
    PromptSpec(
        "creation-draft",
        1,
        "The author's description and answers, turned into new entries to review.",
        _S + "canon_creation_workflow:creation_draft_messages",
        _S + "canon_creation_workflow:CreationDraft",
        role=ModelRole.EXTRACT,
    ),
    PromptSpec(
        "premise-round",
        1,
        "One round of starting a story from the author's own description: the entries it "
        "establishes, to review, and the questions still open (AST-EXP-005).",
        _S + "canon_creation_workflow:premise_messages",
        _S + "canon_creation_workflow:PremiseRound",
        role=ModelRole.EXTRACT,
    ),
    PromptSpec(
        "change-by-instruction",
        # 2: the story bible is listed by the change-story policy (CTX-002), the request's
        # own entries first, with a last line saying how much is not listed.
        # 3: merges as their own change, changes to the plan, the earlier turns of the
        # author's kept conversation, and the material inside markers (AST-EXP-017).
        # 4: an entry's type and a fact's kind can be changed (type_changes,
        # kind_changes), reviewed like every change (AST-EXP-017).
        4,
        "One instruction from the author, worked out into every change it implies.",
        _S + "canon_change_workflow:change_messages",
        _S + "canon_change_workflow:ChangePlan",
        role=ModelRole.CHECK,
    ),
    PromptSpec(
        "revise-proposal",
        1,
        "Edits to suggested changes that are waiting for review, as the author asks.",
        _S + "canon_revise_workflow:revise_messages",
        _S + "canon_revise_workflow:RevisionPlan",
        role=ModelRole.CHECK,
    ),
    PromptSpec(
        "suggest-links",
        # 2: the story bible is listed by the suggest-links policy (CTX-002), entries whose
        # details name others first, with a last line saying how much is not listed.
        # 3: pairs close in meaning to check first, and the material inside markers
        # (AST-EXP-007).
        3,
        "Connections the story bible's own words imply but no fact records yet.",
        _S + "canon_revise_workflow:links_messages",
        _S + "canon_revise_workflow:LinkPlan",
        role=ModelRole.EXTRACT,
    ),
    PromptSpec(
        "plan-questions",
        1,
        "Questions that would let a part of the story's plan be written down.",
        _S + "plan_workflow:plan_questions_messages",
        _S + "canon_character_workflow:CharacterQuestionSheet",
        role=ModelRole.EXTRACT,
    ),
    PromptSpec(
        "plan-draft",
        # 2: each item quotes the author's words it comes from, or none (AST-EXP-013).
        # 3: a drafted scene says what it is for, only in the author's words (STY-003).
        3,
        "What the author said about the story, turned into plan items to review.",
        _S + "plan_workflow:plan_draft_messages",
        _S + "plan_workflow:PlanDraft",
        role=ModelRole.EXTRACT,
    ),
    PromptSpec(
        "plan-next",
        # 2: each item quotes what it builds on, or none (AST-EXP-013).
        2,
        "Two or three directions the story could take next, for the author to choose from.",
        _S + "plan_workflow:plan_next_messages",
        _S + "plan_workflow:DirectionSheet",
        role=ModelRole.EXTRACT,
    ),
    PromptSpec(
        "read-passage",
        # 2: the read-text listing policy (CTX-002), and events and thread steps (EXT-001).
        # 3: changes of state (held, where, status, relationship) and new threads (EXT-001).
        # 4: a kind of fact whose values the author picks lists the author's own values
        # (EXT-001); pasted text linked to a scene lists the plan's threads.
        4,
        "What a passage of the author's writing establishes, as changes to review.",
        _S + "intake_workflow:read_passage_messages",
        _S + "intake_workflow:PassageDraft",
        role=ModelRole.EXTRACT,
    ),
    PromptSpec(
        "read-scene",
        # 2: each fact says whether the scene shows it changing or starting there,
        # instead of whether it was already so; only those take the scene's time.
        # 3: the read-text listing policy (CTX-002), and events (in the scene or not) and
        # thread steps (EXT-001).
        # 4: changes of state and new threads (EXT-001).
        # 5: a kind of fact whose values the author picks lists the author's own values.
        5,
        "A passage of a written scene set at a known story time, read as changes to review; "
        "each fact also says whether the scene shows it changing or starting there.",
        _S + "intake_workflow:read_scene_messages",
        _S + "intake_workflow:SceneDraft",
        role=ModelRole.EXTRACT,
    ),
    PromptSpec(
        "draft-rule",
        # 2: ranges, implications, incompatibilities, exceptions, beliefs and story
        # time, with examples that carry times and beliefs (CON-005, CAN-013).
        2,
        "A continuity rule the author wrote as a sentence, turned into a checkable rule.",
        _S + "rule_workflow:rule_messages",
        _S + "rule_workflow:RuleDraft",
        role=ModelRole.CHECK,
    ),
    PromptSpec(
        "scene-draft",
        # 3: the scene's conditions are given with its context (STY-005).
        # 4: the names of the pictures sent go inside the material's markers (CTX-013).
        # 5: explicit three-zone guardrails/reference/active guidance and optional beat plan (ADR-030).
        # 6: character voice profile/sample anti-verbatim-copying guidance in Zone C (ADR-031).
        6,
        "A draft of one scene, in the author's voice, for them to keep or discard.",
        _S + "studio_service:draft_messages",
        role=ModelRole.DRAFT,
    ),
    PromptSpec(
        "scene-continue",
        1,
        "An incremental continuation of the next beat(s) from the scene's saved prose (ADR-031).",
        _S + "studio_service:continue_messages",
        role=ModelRole.DRAFT,
    ),
    PromptSpec(
        "scene-beat-plan",
        # 2: optional per-beat speaker register hints feeding CHARACTER_VOICES selection (ADR-031).
        2,
        "A brief beat sequence and detail-focus guide prepared before drafting a scene (ADR-030, ADR-031).",
        _S + "studio_service:beat_plan_messages",
        _S + "studio_service:BeatPlan",
        role=ModelRole.CHECK,
    ),
    PromptSpec(
        "character-voice-audition",
        # 2: move sanitized registers and situation inside fenced MATERIAL block (audit hardening).
        2,
        "Solo situational or 2-character banter speech audition candidates for a character (ADR-031).",
        _S + "character_voice_service:audition_messages",
        _S + "character_voice_service:AuditionResult",
        role=ModelRole.DRAFT,
    ),
    PromptSpec(
        "dialogue-voice-polish",
        1,
        "Focused dialogue and close-POV voice polish pass over a drafted scene (ADR-031).",
        _S + "character_voice_service:dialogue_polish_messages",
        role=ModelRole.DRAFT,
    ),
    PromptSpec(
        "dialogue-voice-polish-patches",
        2,
        "Surgical per-line dialogue voice polish inline patch proposals for a scene (ADR-031).",
        _S + "character_voice_service:dialogue_polish_patches_messages",
        _S + "character_voice_service:DialoguePolishPatches",
        role=ModelRole.DRAFT,
    ),
    # A check of a scene, one pass each (CON-008); these replace "scene-review" (3).
    PromptSpec(
        "check-viewpoint",
        1,
        "Notes quoting a scene where its viewpoint character knows too much or a secret slips.",
        _S + "scene_checks:viewpoint_messages",
        _S + "scene_checks:CheckNotes",
        role=ModelRole.CHECK,
    ),
    PromptSpec(
        "check-continuity",
        1,
        "Notes quoting a scene where it goes against the story bible, rules or past events.",
        _S + "scene_checks:continuity_messages",
        _S + "scene_checks:CheckNotes",
        role=ModelRole.CHECK,
    ),
    PromptSpec(
        "check-continuity-group",
        1,
        "Notes quoting some passages of a long scene where they go against the parts of the "
        "story they bear on, for one kind of question (CON-013).",
        _S + "scene_checks:continuity_group_messages",
        _S + "scene_checks:CheckNotes",
        role=ModelRole.CHECK,
    ),
    PromptSpec(
        "check-group",
        1,
        "Notes quoting some passages of a long scene, checked for bodies, objects and cause "
        "or for the story's own rules, with only the parts of the story they bear on "
        "(CON-008, CON-013).",
        _S + "scene_checks:group_messages",
        _S + "scene_checks:CheckNotes",
        role=ModelRole.CHECK,
    ),
    PromptSpec(
        "check-part",
        # v2: includes motivation check in chunked scene passes (CON-008).
        2,
        "Notes quoting one part of a long scene, checked for its viewpoint, voice, clarity "
        "or why characters act, with everything that check reads of the story (CON-013).",
        _S + "scene_checks:part_messages",
        _S + "scene_checks:CheckNotes",
        role=ModelRole.CHECK,
    ),
    PromptSpec(
        "check-plan",
        # 2: an arc stage reached in the scene with no sign of the change (STY-006).
        2,
        "Notes quoting a scene where it goes against, or leaves out, what its plan asks for.",
        _S + "scene_checks:plan_messages",
        _S + "scene_checks:CheckNotes",
        role=ModelRole.CHECK,
    ),
    PromptSpec(
        "check-voice",
        1,
        "Notes quoting a scene where it does not sound like the author's own writing.",
        _S + "scene_checks:voice_messages",
        _S + "scene_checks:CheckNotes",
        role=ModelRole.CHECK,
    ),
    PromptSpec(
        "check-voice-passages",
        1,
        "Notes quoting a few passages the voice measures flagged where they do not sound "
        "like the author, with why each was flagged (CON-018).",
        _S + "scene_checks:voice_passages_messages",
        _S + "scene_checks:CheckNotes",
        role=ModelRole.CHECK,
    ),
    PromptSpec(
        "check-clarity",
        1,
        "Notes quoting passages of a scene a reader could find hard to follow.",
        _S + "scene_checks:clarity_messages",
        _S + "scene_checks:CheckNotes",
        role=ModelRole.CHECK,
    ),
    PromptSpec(
        "check-motivation",
        1,
        "Notes quoting a scene where a character acts against what they want or know.",
        _S + "scene_checks:motivation_messages",
        _S + "scene_checks:CheckNotes",
        role=ModelRole.CHECK,
    ),
    PromptSpec(
        "check-physical",
        1,
        "Notes quoting a scene where bodies, objects, travel or cause and effect do not add up.",
        _S + "scene_checks:physical_messages",
        _S + "scene_checks:CheckNotes",
        role=ModelRole.CHECK,
    ),
    PromptSpec(
        "check-world",
        1,
        "Notes quoting a scene where it breaks the story's own rules, such as its magic's limits.",
        _S + "scene_checks:world_messages",
        _S + "scene_checks:CheckNotes",
        role=ModelRole.CHECK,
    ),
    PromptSpec(
        "check-repetition",
        1,
        "Notes quoting a scene where it unnaturally re-explains already-shown traits or echoes "
        "recent phrasing without a narrative reason (ADR-030).",
        _S + "scene_checks:repetition_messages",
        _S + "scene_checks:CheckNotes",
        role=ModelRole.CHECK,
    ),
    PromptSpec(
        "check-pictures",
        2,
        "Notes quoting a scene where it describes someone or somewhere differently from "
        "their pictures, naming the picture and, where it can, the marked part or the "
        "place in it; the pictures go with the request.",
        _S + "scene_checks:pictures_messages",
        _S + "scene_checks:PictureNotes",
        role=ModelRole.VISION,
    ),
    PromptSpec(
        "describe-picture",
        2,
        "A caption, appearance details, a caption for each part the author marked and the "
        "writing read in one picture, for the author to review; the picture goes with the "
        "request.",
        _S + "media_observations:describe_messages",
        _S + "media_observations:PictureDescription",
        role=ModelRole.VISION,
    ),
    PromptSpec(
        "scene-plan-card",
        1,
        "A scene's plan card (summary, viewpoint, place, who is in it) from its prose.",
        _S + "scene_plan_card:plan_card_messages",
        _S + "scene_plan_card:PlanCardDraft",
        role=ModelRole.EXTRACT,
    ),
    PromptSpec(
        "scene-summary",
        1,
        "A short summary of a scene's prose, kept only when the author accepts it (CTX-006).",
        _S + "scene_summaries:summary_messages",
        _S + "scene_summaries:SceneSummaryDraft",
        role=ModelRole.EXTRACT,
    ),
    PromptSpec(
        "part-summary",
        1,
        "A short summary of a whole arc or beat from its scenes' kept summaries, kept only "
        "when the author accepts it (CTX-006).",
        _S + "scene_summaries:part_summary_messages",
        _S + "scene_summaries:PartSummaryDraft",
        role=ModelRole.EXTRACT,
    ),
    PromptSpec(
        "scene-intent",
        2,
        "A scene's intent (what its viewpoint character wants, what is in the way, how it "
        "ends) from its plan card and prose, each part with the words that show it.",
        _S + "planning_help:scene_intent_messages",
        _S + "planning_help:IntentDraft",
        role=ModelRole.EXTRACT,
    ),
    PromptSpec(
        "bridge-scenes",
        1,
        "One or two scenes to come before a scene and bring about what it needs first.",
        _S + "planning_help:bridge_messages",
        _S + "planning_help:BridgeSheet",
        role=ModelRole.EXTRACT,
    ),
    PromptSpec(
        "arc-stages",
        1,
        "The stages of a character's arc from the arc, the story bible and the plan's scenes, "
        "each with the words that show it (STY-006).",
        _S + "arc_help:arc_stage_messages",
        _S + "arc_help:StageSheet",
        role=ModelRole.EXTRACT,
    ),
    PromptSpec(
        "gap-bridge",
        1,
        "One scene that moves a quiet thread along, or reaches an arc's stage no scene "
        "reaches (STY-004).",
        _S + "arc_help:gap_bridge_messages",
        _S + "planning_help:BridgeSheet",
        role=ModelRole.EXTRACT,
    ),
    PromptSpec(
        "plan-corrections",
        1,
        "A plan of which scenes to change and why, from an audit's findings, each step "
        "citing the findings it answers (CON-011). No prose is written.",
        _S + "correction_plans:corrections_messages",
        _S + "correction_plans:CorrectionSheet",
        role=ModelRole.CHECK,
    ),
    PromptSpec(
        "legacy-character-questions",
        1,
        "Questions about a character, for the older graph tools (local mode only).",
        _S + "character_service:interview_questions_messages",
        _S + "character_service:CharacterQuestionSheet",
        role=ModelRole.EXTRACT,
    ),
    PromptSpec(
        "legacy-graph-update",
        1,
        "Answers about a character as graph changes, for the older graph tools (local only).",
        _S + "character_service:graph_update_messages",
        _S + "character_service:GraphUpdate",
        role=ModelRole.EXTRACT,
    ),
    PromptSpec(
        "inline-comment-assist",
        1,
        "Answers an author's inline comment or proposes a targeted edit or review suggestion (ADR-027).",
        _S + "comment_service:inline_comment_messages",
        role=ModelRole.AGENT,
    ),
    PromptSpec(
        "what-if-sandbox-agent",
        1,
        "Explores a goal inside a forked what-if sandbox branch without touching main canon (ADR-027).",
        _S + "what_if_agent:what_if_agent_messages",
        role=ModelRole.AGENT,
    ),
    PromptSpec(
        "subagent-bundle-audit",
        1,
        "Checks one deterministic scene bundle for a single continuity dimension (HAR-005, ADR-027).",
        _S + "subagent_audit:subagent_bundle_messages",
        _S + "subagent_audit:CandidateFindingSheet",
        role=ModelRole.CHECK,
    ),
    PromptSpec(
        "falsify-findings",
        1,
        "Independently attempts to disprove candidate audit findings against cited evidence (HAR-006, ADR-027).",
        _S + "subagent_audit:falsify_findings_messages",
        _S + "subagent_audit:FalsifierVerdictSheet",
        role=ModelRole.CHECK,
    ),
    PromptSpec(
        "lora-training-caption",
        1,
        "Drafts concise LoRA training captions using a collision-free trigger token (ADR-028).",
        _S + "lora_service:lora_training_caption_messages",
        _S + "lora_service:LoraCaptionSheet",
        role=ModelRole.EXTRACT,
    ),
    PromptSpec(
        "visual-continuity-check",
        1,
        "Checks a generated picture draft against established story facts for visual contradictions (ADR-028).",
        _S + "visual_service:visual_continuity_check_messages",
        _S + "visual_service:VisualCheckSheet",
        role=ModelRole.VISION,
    ),
    PromptSpec(
        "check-plan-drift",
        # 2: fence untrusted scene/plan material and excerpt head+tail prose (audit hardening).
        2,
        "Compares written scenes against planned summaries, goals/obstacles/outcomes, and thread steps (ADR-031, WRT-004).",
        _S + "pacing_service:plan_drift_messages",
        _S + "pacing_service:PlanDriftResult",
        role=ModelRole.CHECK,
    ),
    PromptSpec(
        "beta-reader-scene",
        # 2: fence untrusted prose/memory/lens material and note mid-book scope when memory starts empty.
        2,
        "Spoiler-free simulated beta reader reacting to one scene using only plain prose and its rolling mental model (ADR-031, WRT-005).",
        "backend.domain.beta_reader:beta_reader_scene_messages",
        "backend.domain.beta_reader:BetaSceneReaction",
        role=ModelRole.CHECK,
    ),
    PromptSpec(
        "beta-reader-takeaway",
        # 2: fence untrusted ledger/memory material against prompt injection.
        2,
        "Post-run comparison of intended story reveals and unrevealed secrets against the beta reader's actual mental model (ADR-031, WRT-005).",
        "backend.domain.beta_reader:beta_reader_takeaway_messages",
        "backend.domain.beta_reader:BetaTakeawayReport",
        role=ModelRole.CHECK,
    ),
    PromptSpec(
        "world-research-dossier",
        # 2: fix fence() marker wrapping so open_data/web/manual excerpts and existing mappings are all delivered fenced.
        2,
        "Synthesizes open geographic/encyclopedic data, web excerpts, and manual excerpts into a cited World Dossier with Parallelism Dial adaptation (ADR-032, WLD-001).",
        "backend.domain.world_research:world_research_dossier_messages",
        "backend.domain.world_research:SynthesizedWorldDossier",
        role=ModelRole.AGENT,
    ),
    PromptSpec(
        "world-research-anachronism",
        # 2: fix fence() marker wrapping so dossier_facts and scene_text are delivered inside fence markers.
        2,
        "Checks a real-world grounded scene for geography, travel-time, or historical anachronisms against a saved World Dossier (ADR-032, WLD-001).",
        "backend.domain.world_research:world_research_anachronism_messages",
        "backend.domain.world_research:AnachronismCheckReport",
        role=ModelRole.CHECK,
    ),
    PromptSpec(
        "reply-as-json",
        1,
        "Added to any shaped request for a model that cannot be held to a shape itself.",
        "backend.adapters.ai:prompted_messages",
        role=ModelRole.EXTRACT,
    ),
)

PROMPTS: dict[str, PromptSpec] = {spec.id: spec for spec in _SPECS}


def prompt_version(prompt_id: str) -> str:
    """The recorded version of a listed prompt; an unlisted id is a programming error."""
    return PROMPTS[prompt_id].version_id


def prompt_role(prompt_id: str) -> ModelRole:
    """The task role of a listed prompt (ADR-029)."""
    return PROMPTS[prompt_id].role


__all__ = ["PROMPTS", "Messages", "PromptSpec", "prompt_role", "prompt_version"]
