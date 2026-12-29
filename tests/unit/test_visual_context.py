"""Unit tests for visual context compilation, secrecy gating, and story-time filtering (ADR-028)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from backend.domain.canon.assertions import FactVisibility
from backend.domain.visuals import ThemeId, VisualStyle
from backend.services.visual_context import compile_visual_context

pytestmark = pytest.mark.unit


def _fact(
    predicate: str,
    value: str,
    *,
    vis: FactVisibility = FactVisibility.ORDINARY,
    vf: int | None = None,
    vt: int | None = None,
) -> Any:
    return SimpleNamespace(
        proposition=SimpleNamespace(predicate=predicate, object=SimpleNamespace(value=value)),
        visibility=vis,
        valid_from=SimpleNamespace(tick=vf) if vf is not None else None,
        valid_to=SimpleNamespace(tick=vt) if vt is not None else None,
    )


def test_secret_facts_excluded_by_default_and_story_time_respected() -> None:
    ent = SimpleNamespace(
        id="ent_aria", type="Character", name="Aria", attributes={"hair": "dark", "_tags": ["lead"]}
    )
    style = VisualStyle(
        workspace_id="ws",
        project_id="prj",
        theme_id=ThemeId.ANIME_MANGA,
        base_checkpoint="illustrious-xl-v1",
    )
    facts = [
        _fact("HAS_SCAR", "left cheek scar", vf=10),
        _fact("HAS_MARK", "secret royal brand", vis=FactVisibility.SECRET),
    ]

    young = compile_visual_context(
        target_kind="entity",
        target_id="ent_aria",
        style=style,
        story_time=5,
        entities=[ent],
        facts=facts,
    )
    assert "left cheek scar" not in young.prompt
    assert "secret royal brand" not in young.prompt
    assert "_tags" not in young.prompt
    assert young.secrets_excluded == 1

    older_with_secrets = compile_visual_context(
        target_kind="entity",
        target_id="ent_aria",
        style=style,
        story_time=12,
        include_secrets=True,
        entities=[ent],
        facts=facts,
    )
    assert "left cheek scar" in older_with_secrets.prompt
    assert "secret royal brand" in older_with_secrets.prompt
    assert older_with_secrets.secrets_included is True


def test_fact_active_at_honors_ends_and_valid_until_windows() -> None:
    from backend.services.visual_context import fact_active_at

    canonical = SimpleNamespace(
        starts=SimpleNamespace(at=10),
        ends=SimpleNamespace(at=20),
    )
    assert fact_active_at(canonical, 9) is False
    assert fact_active_at(canonical, 10) is True
    assert fact_active_at(canonical, 19) is True
    assert fact_active_at(canonical, 20) is False

    dated = SimpleNamespace(
        valid_from=SimpleNamespace(earliest=5, latest=7),
        valid_until=SimpleNamespace(earliest=12, latest=15),
    )
    assert fact_active_at(dated, 4) is False
    assert fact_active_at(dated, 5) is True
    assert fact_active_at(dated, 14) is True
    assert fact_active_at(dated, 15) is False
