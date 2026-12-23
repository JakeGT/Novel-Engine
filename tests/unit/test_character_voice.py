"""Unit tests for character voice profiles, speech sample selection, beat sheets, and context placement (ADR-031)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from backend.domain.character_voice import (
    BeatStatus,
    CharacterVoiceProfile,
    CharacterVoiceSample,
    SampleOrigin,
    SampleStatus,
    SceneBeat,
    SceneBeatSheet,
    SpeechRules,
    format_beat_sheet_for_prompt,
    format_character_voice_block,
    resolve_voice_profile,
    select_samples_for_scene,
    tail_continuation_anchor,
)
from backend.domain.check_passes import PASS_SECTIONS, CheckPass
from backend.domain.context import (
    SECTION_ORDER,
    SECTION_ZONE,
    SPOTLIGHTABLE_SECTIONS,
    ContextSection,
    ContextZone,
)

pytestmark = pytest.mark.unit


def _t(minutes: int) -> datetime:
    return datetime(2026, 12, 20, 12, 0, tzinfo=UTC) + timedelta(minutes=minutes)


def test_resolve_voice_profile_prefers_branch_and_story_time_window() -> None:
    main_default = CharacterVoiceProfile(
        workspace_id="w",
        project_id="p",
        id="cvp_main",
        entity_id="e_mara",
        speech_rules=SpeechRules(cadence="clipped"),
        updated_at=_t(1),
    )
    main_late = CharacterVoiceProfile(
        workspace_id="w",
        project_id="p",
        id="cvp_late",
        entity_id="e_mara",
        applies_from=10.0,
        applies_until=20.0,
        speech_rules=SpeechRules(cadence="weary and slow"),
        updated_at=_t(2),
    )
    branch_override = CharacterVoiceProfile(
        workspace_id="w",
        project_id="p",
        id="cvp_branch",
        entity_id="e_mara",
        branch_id="br_whatif",
        speech_rules=SpeechRules(cadence="reckless"),
        updated_at=_t(0),
    )

    # At early story time (moment=3), timed late profile is ignored; untimed main wins.
    picked_early = resolve_voice_profile(
        [main_default, main_late, branch_override], branch_id=None, scene_moment=3.0
    )
    assert picked_early is not None and picked_early.id == "cvp_main"

    # At moment=15, timed main profile outranks untimed default.
    picked_late = resolve_voice_profile(
        [main_default, main_late, branch_override], branch_id=None, scene_moment=15.0
    )
    assert picked_late is not None and picked_late.id == "cvp_late"

    # Inside the What-If branch, branch override outranks main profiles.
    picked_branch = resolve_voice_profile(
        [main_default, main_late, branch_override], branch_id="br_whatif", scene_moment=15.0
    )
    assert picked_branch is not None and picked_branch.id == "cvp_branch"


def test_select_samples_excludes_proposed_and_ranks_pinned_partner_register_branch() -> None:
    samples = [
        CharacterVoiceSample(
            workspace_id="w",
            project_id="p",
            id="s_proposed",
            entity_id="e_mara",
            line="Proposed line that must never leak into drafting.",
            origin=SampleOrigin.AUDITION,
            status=SampleStatus.PROPOSED,
            pinned=True,
            created_at=_t(10),
        ),
        CharacterVoiceSample(
            workspace_id="w",
            project_id="p",
            id="s_discarded",
            entity_id="e_mara",
            line="Discarded line.",
            status=SampleStatus.DISCARDED,
            created_at=_t(9),
        ),
        CharacterVoiceSample(
            workspace_id="w",
            project_id="p",
            id="s_plain",
            entity_id="e_mara",
            line="Check the tide tables.",
            created_at=_t(1),
        ),
        CharacterVoiceSample(
            workspace_id="w",
            project_id="p",
            id="s_partner",
            entity_id="e_mara",
            line="You owe me two lanterns, Tobin.",
            partner_entity_id="e_tobin",
            register_tag="under_pressure",
            created_at=_t(2),
        ),
        CharacterVoiceSample(
            workspace_id="w",
            project_id="p",
            id="s_pinned",
            entity_id="e_mara",
            line="Save the speech for the magistrate.",
            pinned=True,
            created_at=_t(3),
        ),
        CharacterVoiceSample(
            workspace_id="w",
            project_id="p",
            id="s_dup",
            entity_id="e_mara",
            line="  save the speech for the magistrate. ",
            created_at=_t(4),
        ),
        CharacterVoiceSample(
            workspace_id="w",
            project_id="p",
            id="s_branch",
            entity_id="e_mara",
            branch_id="br_alt",
            line="Burn the ledger before dawn.",
            created_at=_t(0),
        ),
    ]

    chosen_main = select_samples_for_scene(
        samples,
        branch_id=None,
        partner_ids=["e_tobin"],
        desired_registers=["under_pressure"],
        max_samples=3,
    )
    ids = [s.id for s in chosen_main]
    assert "s_proposed" not in ids
    assert "s_discarded" not in ids
    assert "s_branch" not in ids
    assert "s_dup" not in ids
    assert ids == ["s_pinned", "s_partner", "s_plain"]

    chosen_branch = select_samples_for_scene(
        samples,
        branch_id="br_alt",
        partner_ids=["e_tobin"],
        desired_registers=["under_pressure"],
        max_samples=2,
    )
    assert [s.id for s in chosen_branch] == ["s_branch", "s_pinned"]


def test_formatters_and_continuation_anchor() -> None:
    profile = CharacterVoiceProfile(
        workspace_id="w",
        project_id="p",
        id="cvp_1",
        entity_id="e_mara",
        speech_rules=SpeechRules(cadence="clipped", never_does="apologizes first"),
    )
    sample = CharacterVoiceSample(
        workspace_id="w",
        project_id="p",
        id="cvs_1",
        entity_id="e_mara",
        line="Keep moving or stay in the dark.",
        register_tag="under_pressure",
        partner_entity_id="e_tobin",
        note="short imperative",
    )
    block = format_character_voice_block(
        "Mara", profile, [sample], partner_names={"e_tobin": "Tobin"}
    )
    assert "never copy verbatim" in block
    assert "[under_pressure, to Tobin]" in block
    assert "Keep moving or stay in the dark." in block

    sheet = SceneBeatSheet(
        workspace_id="w",
        project_id="p",
        id="sbs_1",
        plan_id="pln_1",
        opening_bridge="Pick up after the bell tolls.",
        beats=(
            SceneBeat(id="b1", text="Mara hides the key.", status=BeatStatus.DRAFTED),
            SceneBeat(
                id="b2",
                text="Tobin asks for the ledger.",
                speaker_registers={"Mara": "guarded"},
                status=BeatStatus.PLANNED,
            ),
        ),
        show_details=("salt crust on boots",),
        keep_silent=("scar on cheek",),
    )
    guide = format_beat_sheet_for_prompt(sheet, only_planned=True)
    assert "Mara hides the key." not in guide
    assert "Tobin asks for the ledger. [voice registers: Mara: guarded]" in guide
    assert "Keep silent" in guide

    p1 = " ".join(f"a{i}" for i in range(180))
    p2 = " ".join(f"b{i}" for i in range(180))
    p3 = " ".join(f"c{i}" for i in range(180))
    anchor = tail_continuation_anchor(f"{p1}\n\n{p2}\n\n{p3}", max_words=400)
    assert "a0" not in anchor
    assert "b0" in anchor and "c179" in anchor


def test_character_voices_lives_in_zone_c_and_feeds_voice_check_pass() -> None:
    assert SECTION_ZONE[ContextSection.CHARACTER_VOICES] is ContextZone.ACTIVE
    assert ContextSection.CHARACTER_VOICES not in SPOTLIGHTABLE_SECTIONS
    assert SECTION_ORDER.index(ContextSection.CHARACTER_VOICES) < SECTION_ORDER.index(
        ContextSection.SCENE
    )
    assert ContextSection.CHARACTER_VOICES in PASS_SECTIONS[CheckPass.VOICE]
