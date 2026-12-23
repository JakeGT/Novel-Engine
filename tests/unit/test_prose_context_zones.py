"""Unit tests for ADR-030: three-zone context rendering, spotlight pins, paragraph-snapped
tail extraction, beat-plan prompts, and the repetition check pass."""

from __future__ import annotations

import pytest

from backend.domain.check_passes import (
    DEFAULT_PASSES,
    OPTIONAL_PASSES,
    PASS_ORDER,
    PASS_SECTIONS,
    CheckPass,
)
from backend.domain.context import (
    SCENE_DRAFT_POLICY,
    ContextItem,
    ContextSection,
    LeftOut,
    assemble,
)
from backend.services.context_service import _tail
from backend.services.scene_checks import (
    PART_PASSES,
    part_messages,
    repetition_messages,
)
from backend.services.studio_service import (
    BeatPlan,
    _format_beat_plan,
    beat_plan_messages,
    draft_messages,
)

pytestmark = pytest.mark.unit


def _item(
    key: str,
    section: ContextSection,
    text: str = "sample detail",
    *,
    score: float = 1.0,
    hard: bool = False,
) -> ContextItem:
    return ContextItem(
        key=key,
        section=section,
        text=text,
        reason="because",
        authority="fact",
        record_type="fact",
        record_id=key,
        score=score,
        hard=hard,
    )


def test_three_zone_ordering_places_guardrails_top_reference_middle_active_bottom() -> None:
    manifest = assemble(
        [
            _item("scene", ContextSection.SCENE, "Write the harbor confrontation.", hard=True),
            _item("before", ContextSection.BEFORE, "From the end of B: Fog swallowed the quay."),
            _item("cast", ContextSection.CAST, "Mara Voss (character): scar on cheek."),
            _item("rule", ContextSection.RULES, "No lamp may be lit after midnight."),
            _item("knows", ContextSection.KNOWS, "Mara knows Tobin is late."),
        ]
    )
    assert manifest.policy_version == SCENE_DRAFT_POLICY.version == "scene-draft/5"
    rendered = manifest.rendered
    guardrails_pos = rendered.index("# Continuity guardrails (do not contradict)")
    reference_pos = rendered.index("# Background reference (continuity only — not a checklist)")
    active_pos = rendered.index("# Active scene (continue from here and bring onto the page)")
    assert guardrails_pos < reference_pos < active_pos
    assert rendered.index("## Rules of this story") < rendered.index(
        "## What the viewpoint character knows"
    )
    assert rendered.index("## Who and what is in the scene") < rendered.index(
        "## How the scene before ends"
    )
    assert rendered.index("## How the scene before ends") < rendered.index("## The scene")


def test_spotlight_promotes_reference_item_to_active_zone_and_never_promotes_secrets() -> None:
    manifest = assemble(
        [
            _item("scene", ContextSection.SCENE, "Mara climbs the lighthouse stairs.", hard=True),
            _item("trait", ContextSection.CAST, "Mara Voss: fractured ankle from the pier."),
            _item("secret", ContextSection.SECRETS, "Tobin sold the harbor map."),
        ],
        spotlights=["trait", "secret"],
        include_secrets=False,
    )
    by_key = {item.key: item for item in manifest.items}
    assert "trait" in by_key
    assert by_key["trait"].section is ContextSection.SPOTLIGHT
    assert "trait" in manifest.spotlights
    assert "## Bring into this scene (spotlighted by the author)" in manifest.rendered
    # Security invariant: spotlighting a secret MUST NOT bypass include_secrets or promote it.
    assert "secret" not in by_key
    assert "secret" not in manifest.spotlights
    assert [(o.item.key, o.reason) for o in manifest.left_out] == [("secret", LeftOut.SECRET)]


def test_spotlight_never_promotes_secret_even_when_include_secrets_is_true() -> None:
    manifest = assemble(
        [
            _item("scene", ContextSection.SCENE, "Mara waits.", hard=True),
            _item("secret", ContextSection.SECRETS, "Tobin is the informer."),
        ],
        spotlights=["secret"],
        include_secrets=True,
    )
    by_key = {item.key: item for item in manifest.items}
    assert by_key["secret"].section is ContextSection.SECRETS
    assert "secret" not in manifest.spotlights


def test_tail_snaps_to_clean_paragraph_boundary_when_available() -> None:
    p1 = " ".join(f"alpha{i}" for i in range(60))
    p2 = " ".join(f"beta{i}" for i in range(40))
    p3 = " ".join(f"gamma{i}" for i in range(40))
    text = f"{p1}\n\n{p2}\n\n{p3}"

    snippet, start = _tail(text, 100)
    assert snippet.startswith("… beta0")
    assert text[start:].startswith("beta0")
    assert "alpha59" not in snippet
    assert snippet.endswith("gamma39")


def test_tail_falls_back_to_word_boundary_for_single_long_paragraph() -> None:
    text = " ".join(f"w{i}" for i in range(200))
    snippet, start = _tail(text, 50)
    assert snippet.startswith("… w150")
    assert text[start:].startswith("w150")


def test_repetition_pass_is_optional_and_reads_spotlight_and_recent_prose() -> None:
    assert CheckPass.REPETITION in PASS_ORDER
    assert CheckPass.REPETITION in OPTIONAL_PASSES
    assert CheckPass.REPETITION not in DEFAULT_PASSES
    assert CheckPass.REPETITION in PART_PASSES
    sections = PASS_SECTIONS[CheckPass.REPETITION]
    assert {ContextSection.CAST, ContextSection.BEFORE, ContextSection.SPOTLIGHT}.issubset(sections)

    msgs = repetition_messages("## Who and what is in the scene\n- Mara.", "Mara touched her scar.")
    assert "Bring into this scene" in msgs[0]["content"]
    part = part_messages("repetition", "## Cast\n- Mara.", "Mara touched her scar.", "Part 1 of 2")
    assert "part 1 of 2" in part[0]["content"]


def test_beat_plan_and_draft_messages_v5_integrate_three_zone_guidance() -> None:
    plan = BeatPlan(
        opening_bridge="Pick up after the bell without repeating the fog description.",
        beats=["Mara confronts Tobin.", "Tobin denies selling the map."],
        show_details=["Mara's wet lantern oil on her cuffs"],
        keep_silent=["Mara's cheek scar"],
    )
    formatted = _format_beat_plan(plan)
    assert "## Scene beat & detail focus" in formatted
    assert "1. Mara confronts Tobin." in formatted
    assert "Keep silent" in formatted

    plan_msgs = beat_plan_messages("# Active scene\n## The scene\n- Harbor.", 800, "Quiet.", "Mara")
    assert "keep_silent" in plan_msgs[0]["content"]

    draft_msgs = draft_messages(
        "# Active scene\n## The scene\n- Harbor.",
        "Crisp.",
        800,
        "Quiet.",
        "Mara",
        beat_plan=formatted,
    )
    assert "Continuity guardrails" in draft_msgs[0]["content"]
    assert "Background reference" in draft_msgs[0]["content"]
    assert "never a checklist" in draft_msgs[0]["content"]
    assert formatted in draft_msgs[1]["content"]


def test_tail_keeps_first_full_paragraph_when_window_already_aligned() -> None:
    text = "outside\r\n\r\n  first second\n\nthird fourth fifth sixth"
    snippet, offset = _tail(text, 6)
    assert snippet == "… first second\n\nthird fourth fifth sixth"
    assert offset == text.index("first")
