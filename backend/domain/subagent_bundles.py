"""Deterministic delta bundling for parallel subagent audits (HAR-005, ADR-027)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum


class ReviewDimension(StrEnum):
    POV = "pov"
    TIMELINE = "timeline"
    STATE = "state"
    PROMISES = "promises"
    RULES = "rules"
    VOICE = "voice"
    VISUALS = "visuals"


DIMENSION_LABELS: dict[ReviewDimension, str] = {
    ReviewDimension.POV: "Viewpoint and secrets",
    ReviewDimension.TIMELINE: "Order and story time",
    ReviewDimension.STATE: "Bodies, objects, and state",
    ReviewDimension.PROMISES: "Setups and payoffs",
    ReviewDimension.RULES: "Story rules",
    ReviewDimension.VOICE: "Voice and clarity",
    ReviewDimension.VISUALS: "Visual details",
}

DEFAULT_MAX_BUNDLE_TOKENS = 6000
DEFAULT_DIMENSIONS: tuple[ReviewDimension, ...] = (
    ReviewDimension.POV,
    ReviewDimension.TIMELINE,
    ReviewDimension.STATE,
    ReviewDimension.PROMISES,
    ReviewDimension.RULES,
    ReviewDimension.VOICE,
)


@dataclass(frozen=True)
class BundleSceneInput:
    scene_id: str
    title: str
    order_key: int
    entity_ids: tuple[str, ...]
    prose_words: int
    prose_excerpt: str = ""
    changed: bool = True

    @property
    def estimated_tokens(self) -> int:
        return max(120, int(self.prose_words * 1.35) + 120 + len(self.entity_ids) * 40)


@dataclass(frozen=True)
class ReviewUnit:
    id: str
    dimension: ReviewDimension
    scene_ids: tuple[str, ...]
    entity_ids: tuple[str, ...]
    estimated_tokens: int
    reason: str
    truncated_fallback: bool = False


@dataclass(frozen=True)
class ReviewBundlePlan:
    units: tuple[ReviewUnit, ...]
    total_estimated_tokens: int
    scenes_covered: tuple[str, ...]
    coverage_complete: bool
    fallback_notes: tuple[str, ...] = ()


def build_review_bundles(
    scenes: Sequence[BundleSceneInput],
    *,
    dimensions: Sequence[ReviewDimension] = DEFAULT_DIMENSIONS,
    max_bundle_tokens: int = DEFAULT_MAX_BUNDLE_TOKENS,
) -> ReviewBundlePlan:
    """Group scenes deterministically into bounded per-dimension review units.

    Calls no model. Every scene passed in is placed in at least one unit per requested
    dimension. When a single scene alone exceeds ``max_bundle_tokens``, it gets its own
    unit flagged ``truncated_fallback=True`` so callers disclose the reduced context.
    """
    ordered = sorted(scenes, key=lambda s: (s.order_key, s.scene_id))
    cap = max(400, int(max_bundle_tokens))
    dims = tuple(dict.fromkeys(dimensions)) or DEFAULT_DIMENSIONS
    units: list[ReviewUnit] = []
    fallback_notes: list[str] = []

    for dim in dims:
        current_scenes: list[BundleSceneInput] = []
        current_entities: list[str] = []
        current_tokens = 0
        seq = 0

        def flush(
            *,
            dim_val: ReviewDimension = dim,
            truncated: bool = False,
            reason: str = "grouped scenes",
        ) -> None:
            nonlocal seq, current_scenes, current_entities, current_tokens
            if not current_scenes:
                return
            seq += 1
            unit_tokens = min(cap, current_tokens) if truncated else current_tokens
            units.append(
                ReviewUnit(
                    id=f"bnd_{dim_val.value}_{seq:02d}",
                    dimension=dim_val,
                    scene_ids=tuple(s.scene_id for s in current_scenes),
                    entity_ids=tuple(dict.fromkeys(current_entities)),
                    estimated_tokens=unit_tokens,
                    reason=reason,
                    truncated_fallback=truncated,
                )
            )
            current_scenes = []
            current_entities = []
            current_tokens = 0

        for scene in ordered:
            est = scene.estimated_tokens
            if est > cap:
                flush(reason="kept under token ceiling")
                current_scenes = [scene]
                current_entities = list(scene.entity_ids)
                current_tokens = est
                fallback_notes.append(
                    f"Scene “{scene.title}” exceeds the {cap}-token bundle cap and will be checked with a truncated excerpt."
                )
                flush(
                    truncated=True,
                    reason=f"single oversized scene ({est} > {cap} tokens)",
                )
                continue
            if current_scenes and current_tokens + est > cap:
                flush(reason="split to respect token ceiling")
            current_scenes.append(scene)
            current_entities.extend(scene.entity_ids)
            current_tokens += est
        flush(reason="connected scenes for dimension")

    covered = tuple(s.scene_id for s in ordered)
    total_tokens = sum(u.estimated_tokens for u in units)
    covered_in_units = {sid for u in units for sid in u.scene_ids}
    return ReviewBundlePlan(
        units=tuple(units),
        total_estimated_tokens=total_tokens,
        scenes_covered=covered,
        coverage_complete=(not ordered) or covered_in_units.issuperset(covered),
        fallback_notes=tuple(dict.fromkeys(fallback_notes)),
    )


__all__ = [
    "DEFAULT_DIMENSIONS",
    "DEFAULT_MAX_BUNDLE_TOKENS",
    "DIMENSION_LABELS",
    "BundleSceneInput",
    "ReviewBundlePlan",
    "ReviewDimension",
    "ReviewUnit",
    "build_review_bundles",
]
