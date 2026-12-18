"""Unit tests for deterministic delta review bundling (HAR-005, ADR-027)."""

from __future__ import annotations

import pytest

from backend.domain.subagent_bundles import (
    BundleSceneInput,
    ReviewDimension,
    build_review_bundles,
)

pytestmark = pytest.mark.unit


def test_bundles_are_deterministic_and_split_by_token_cap() -> None:
    scenes = [
        BundleSceneInput(
            scene_id="sc_b", title="Two", order_key=2, entity_ids=("ent_1",), prose_words=200
        ),
        BundleSceneInput(
            scene_id="sc_a",
            title="One",
            order_key=1,
            entity_ids=("ent_1", "ent_2"),
            prose_words=200,
        ),
        BundleSceneInput(
            scene_id="sc_c", title="Three", order_key=3, entity_ids=("ent_2",), prose_words=200
        ),
    ]
    p1 = build_review_bundles(
        scenes,
        dimensions=(ReviewDimension.POV, ReviewDimension.TIMELINE),
        max_bundle_tokens=700,
    )
    p2 = build_review_bundles(
        list(reversed(scenes)),
        dimensions=(ReviewDimension.POV, ReviewDimension.TIMELINE),
        max_bundle_tokens=700,
    )
    assert p1 == p2
    assert p1.coverage_complete is True
    assert p1.scenes_covered == ("sc_a", "sc_b", "sc_c")
    assert len(p1.units) >= 4
    assert all(u.estimated_tokens <= 700 for u in p1.units)


def test_oversized_single_scene_sets_truncated_fallback_flag() -> None:
    big = BundleSceneInput(
        scene_id="sc_huge", title="Long siege", order_key=1, entity_ids=(), prose_words=5000
    )
    plan = build_review_bundles([big], dimensions=(ReviewDimension.STATE,), max_bundle_tokens=1000)
    assert len(plan.units) == 1
    assert plan.units[0].truncated_fallback is True
    assert plan.coverage_complete is True
    assert len(plan.fallback_notes) == 1
