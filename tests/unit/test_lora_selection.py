"""Unit tests for trigger-word collision avoidance and time/branch LoRA selection (ADR-028)."""

from __future__ import annotations

import pytest

from backend.domain.visuals import LoraAdapter, LoraScopeKind, LoraStatus, ThemeId
from backend.services.lora_service import make_trigger_word
from backend.services.visual_context import select_active_loras

pytestmark = pytest.mark.unit


def test_trigger_word_avoids_collisions() -> None:
    used = {"ne_aria_01", "ne_aria_02"}
    assert make_trigger_word("Aria", used) == "ne_aria_03"


def test_time_window_checkpoint_and_what_if_branch_selection() -> None:
    young = LoraAdapter(
        workspace_id="ws",
        project_id="prj",
        id="lra_young",
        dataset_id="d1",
        entity_id="ent_aria",
        scope_kind=LoraScopeKind.CHARACTER,
        name="Young Aria",
        trigger_word="ne_aria_young",
        theme_id=ThemeId.ANIME_MANGA,
        base_checkpoint="illustrious-xl-v1",
        status=LoraStatus.ACTIVE,
        applies_from=0,
        applies_until=10,
    )
    scarred = LoraAdapter(
        workspace_id="ws",
        project_id="prj",
        id="lra_scarred",
        dataset_id="d2",
        entity_id="ent_aria",
        scope_kind=LoraScopeKind.CHARACTER,
        name="Scarred Aria",
        trigger_word="ne_aria_scarred",
        theme_id=ThemeId.ANIME_MANGA,
        base_checkpoint="illustrious-xl-v1",
        status=LoraStatus.ACTIVE,
        applies_from=10,
        applies_until=None,
    )
    wrong_ckpt = LoraAdapter(
        workspace_id="ws",
        project_id="prj",
        id="lra_wrong",
        dataset_id="d3",
        entity_id="ent_aria",
        scope_kind=LoraScopeKind.CHARACTER,
        name="Flux Aria",
        trigger_word="ne_aria_flux",
        theme_id=ThemeId.REALISM,
        base_checkpoint="flux-dev-v1",
        status=LoraStatus.ACTIVE,
    )
    what_if_aria = LoraAdapter(
        workspace_id="ws",
        project_id="prj",
        id="lra_wi",
        dataset_id="d4",
        entity_id="ent_aria",
        scope_kind=LoraScopeKind.CHARACTER,
        name="What-If Aria",
        trigger_word="ne_aria_wi",
        theme_id=ThemeId.ANIME_MANGA,
        base_checkpoint="illustrious-xl-v1",
        status=LoraStatus.ACTIVE,
        branch_id="br_what_if",
    )

    at_5 = select_active_loras(
        [young, scarred, wrong_ckpt],
        base_checkpoint="illustrious-xl-v1",
        entity_ids=["ent_aria"],
        story_time=5,
    )
    assert [a.id for a in at_5] == ["lra_young"]

    at_12 = select_active_loras(
        [young, scarred, wrong_ckpt],
        base_checkpoint="illustrious-xl-v1",
        entity_ids=["ent_aria"],
        story_time=12,
    )
    assert [a.id for a in at_12] == ["lra_scarred"]

    in_branch = select_active_loras(
        [young, scarred, what_if_aria],
        base_checkpoint="illustrious-xl-v1",
        entity_ids=["ent_aria"],
        branch_id="br_what_if",
        story_time=12,
    )
    assert [a.id for a in in_branch] == ["lra_wi"]
