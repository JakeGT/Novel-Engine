"""Unit tests for Wave 3B domain logic: [TK] markers, book pacing, and beta reader spoiler blindness (ADR-031)."""

from __future__ import annotations

import pytest

from backend.domain.beta_reader import (
    BetaLens,
    BetaSceneInput,
    ReaderMentalModel,
    beta_reader_scene_messages,
)
from backend.domain.pacing import PacingSceneInput, analyze_book_pacing
from backend.domain.scene_intent import SceneIntent
from backend.domain.tk_markers import scan_tk_markers, strip_story_marks, strip_tk_markers

pytestmark = pytest.mark.unit


def test_tk_marker_scanner_extracts_exact_offsets_and_notes() -> None:
    text = (
        "Mara stepped onto the pier [TK: check tide height].\n"
        "A gull circled overhead [TK] while she checked [[TK - add ship name]].\n"
        "The code [TKN] is not a marker, nor is [TKX: nope]."
    )
    markers = scan_tk_markers(text)
    assert len(markers) == 3

    assert markers[0].raw == "[TK: check tide height]"
    assert markers[0].note == "check tide height"
    assert markers[0].line_number == 1
    assert text[markers[0].start : markers[0].end] == "[TK: check tide height]"

    assert markers[1].raw == "[TK]"
    assert markers[1].note == ""
    assert markers[1].line_number == 2
    assert text[markers[1].start : markers[1].end] == "[TK]"

    assert markers[2].raw == "[[TK - add ship name]]"
    assert markers[2].note == "add ship name"
    assert markers[2].line_number == 2
    assert text[markers[2].start : markers[2].end] == "[[TK - add ship name]]"

    stripped = strip_tk_markers(text)
    assert "[TK]" not in stripped
    assert "[TK:" not in stripped
    assert "[[TK" not in stripped
    assert "pier." in stripped
    assert "[TKN]" in stripped


def test_strip_story_marks_preserves_tk_and_unwraps_mentions() -> None:
    raw = '@"Mara Voss" met @Tobin near [[Lantern Harbor]] [TK: weather].'
    cleaned = strip_story_marks(raw)
    assert cleaned == "Mara Voss met Tobin near Lantern Harbor [TK: weather]."


def test_analyze_book_pacing_detects_pov_gaps_streaks_and_rollups() -> None:
    action_prose = "He ran. Shots cracked. Door slammed. Glass fell. Fire spread."
    quiet_prose = (
        "Throughout the long afternoon she considered every quiet consequence of the treaty "
        "signed during the winter assembly across the wide stone courtyard by the northern river. "
        "Nothing stirred beneath the heavy clouds while distant bells rang across the old district "
        "and memories of earlier voyages drifted slowly back through the dim corridor."
    )
    scenes = [
        PacingSceneInput(
            plan_id="s1",
            title="Opening",
            arc_id="a1",
            arc_title="Act I",
            beat_id="b1",
            beat_title="Setup",
            pov_entity_id="mara",
            pov_name="Mara",
            planned_summary="Mara leaves port.",
            intent=SceneIntent(goal="Board ship", obstacle="Guard", outcome="yes"),
            written_text=action_prose + " [TK: ship name]",
        ),
        PacingSceneInput(
            plan_id="s2",
            title="Watch",
            arc_id="a1",
            arc_title="Act I",
            beat_id="b1",
            beat_title="Setup",
            pov_entity_id="tobin",
            pov_name="Tobin",
            intent=SceneIntent(goal="Check ledger", obstacle="Lock", outcome="yes"),
            written_text=action_prose,
        ),
        PacingSceneInput(
            plan_id="s3",
            title="Dock",
            arc_id="a1",
            arc_title="Act I",
            beat_id="b1",
            beat_title="Setup",
            pov_entity_id="tobin",
            pov_name="Tobin",
            intent=SceneIntent(goal="Find witness", obstacle="Fog", outcome="no"),
            written_text=action_prose,
        ),
        PacingSceneInput(
            plan_id="s4",
            title="Calm 1",
            arc_id="a2",
            arc_title="Act II",
            pov_entity_id="tobin",
            pov_name="Tobin",
            written_text=quiet_prose,
        ),
        PacingSceneInput(
            plan_id="s5",
            title="Calm 2",
            arc_id="a2",
            arc_title="Act II",
            pov_entity_id="tobin",
            pov_name="Tobin",
            written_text=quiet_prose,
        ),
        PacingSceneInput(
            plan_id="s6",
            title="Return",
            arc_id="a2",
            arc_title="Act II",
            pov_entity_id="mara",
            pov_name="Mara",
            written_text=quiet_prose,
        ),
    ]
    report = analyze_book_pacing(scenes)
    assert report.total_scenes == 6
    assert report.written_scenes == 6
    assert report.total_tk_markers == 1
    assert len(report.arcs) == 2

    mara_row = next(p for p in report.pov_balance if p.entity_id == "mara")
    assert mara_row.max_gap_scenes == 4
    assert mara_row.gap_warning is True

    alert_kinds = {a.kind for a in report.alerts}
    assert "pov_gap" in alert_kinds
    assert "action_streak" in alert_kinds
    assert "quiet_streak" in alert_kinds
    assert "flat_outcomes" in alert_kinds


def test_beta_reader_scene_input_and_prompt_are_strictly_spoiler_free() -> None:
    scene_input = BetaSceneInput.from_raw_prose(
        scene_number=1,
        scene_title="Lantern Quay",
        raw_prose='@"Mara Voss" handed @Tobin a sealed envelope under the rain.',
        prior_mental_model=ReaderMentalModel(),
    )
    assert "@" not in scene_input.plain_prose
    assert "Mara Voss handed Tobin a sealed envelope under the rain." == scene_input.plain_prose

    msgs = beta_reader_scene_messages(
        scene_input=scene_input,
        lens=BetaLens.SKEPTIC,
        custom_lens="Pay close attention to unreliable narrators.",
    )
    combined = "\n".join(m["content"] for m in msgs)
    assert "opening the book on Scene 1 with no prior knowledge" in combined
    assert "Mara Voss handed Tobin" in combined
    assert "unreliable narrators" in combined
