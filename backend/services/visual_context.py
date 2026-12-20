"""Canon-grounded visual context compilation and time/branch LoRA resolution (ADR-028)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from backend.domain.canon.assertions import FactVisibility
from backend.domain.visuals import (
    LoraAdapter,
    LoraScopeKind,
    LoraStatus,
    VisualContextManifest,
    VisualStyle,
)


def _time_bound(when: Any, *, is_end: bool) -> float | None:
    if when is None:
        return None
    if isinstance(when, (int, float)):
        return float(when)
    tick = getattr(when, "tick", None)
    if isinstance(tick, (int, float)):
        return float(tick)
    at = getattr(when, "at", None)
    if isinstance(at, (int, float)):
        return float(at)
    earliest = getattr(when, "earliest", None)
    latest = getattr(when, "latest", None)
    chosen = latest if is_end else earliest
    fallback = earliest if is_end else latest
    if isinstance(chosen, (int, float)):
        return float(chosen)
    if isinstance(fallback, (int, float)):
        return float(fallback)
    return None


def fact_active_at(fact: Any, story_time: int | None) -> bool:
    """Return True when a fact's validity window includes ``story_time`` (or unbounded)."""
    if story_time is None:
        return True
    vf = getattr(fact, "starts", None)
    if vf is None:
        vf = getattr(fact, "valid_from", None)
    vt = getattr(fact, "ends", None)
    if vt is None:
        vt = getattr(fact, "valid_to", None)
    vf_val = _time_bound(vf, is_end=False)
    vt_val = _time_bound(vt, is_end=True)
    if vf_val is not None and story_time < vf_val:
        return False
    if vt_val is not None and story_time >= vt_val:
        return False
    return True


def select_active_loras(
    adapters: Sequence[LoraAdapter],
    *,
    base_checkpoint: str,
    entity_ids: Sequence[str] = (),
    branch_id: str | None = None,
    story_time: int | None = None,
    style_lora_id: str | None = None,
) -> list[LoraAdapter]:
    """Select active LoRAs matching checkpoint, branch inheritance, and story-time window.

    A branch-specific adapter overrides a main-branch adapter for the same entity.
    """
    wanted_entities = set(entity_ids)
    eligible: list[LoraAdapter] = []
    for adapter in adapters:
        if adapter.status is not LoraStatus.ACTIVE:
            continue
        if adapter.base_checkpoint != base_checkpoint:
            continue
        # Branch check: None means main line (inherited by What-If branches).
        if adapter.branch_id is not None and adapter.branch_id != branch_id:
            continue
        # Story-time window check: [applies_from, applies_until).
        if story_time is not None:
            if adapter.applies_from is not None and story_time < adapter.applies_from:
                continue
            if adapter.applies_until is not None and story_time >= adapter.applies_until:
                continue
        if style_lora_id and adapter.id == style_lora_id:
            eligible.append(adapter)
            continue
        if adapter.scope_kind is LoraScopeKind.STYLE and not style_lora_id:
            eligible.append(adapter)
            continue
        if adapter.entity_id and adapter.entity_id in wanted_entities:
            eligible.append(adapter)

    # Prefer branch-specific over main-line per entity, then newest/narrowest time window.
    by_slot: dict[tuple[str, str], LoraAdapter] = {}
    for adapter in eligible:
        slot_key = (adapter.scope_kind.value, adapter.entity_id or "style")
        prev = by_slot.get(slot_key)
        if prev is None:
            by_slot[slot_key] = adapter
            continue
        prev_score = (
            1 if (branch_id is not None and prev.branch_id == branch_id) else 0,
            prev.applies_from if prev.applies_from is not None else -1,
            prev.activated_at.timestamp() if prev.activated_at else 0.0,
        )
        cur_score = (
            1 if (branch_id is not None and adapter.branch_id == branch_id) else 0,
            adapter.applies_from if adapter.applies_from is not None else -1,
            adapter.activated_at.timestamp() if adapter.activated_at else 0.0,
        )
        if cur_score > prev_score:
            by_slot[slot_key] = adapter

    return list(by_slot.values())


def _fact_text(fact: Any) -> str:
    prop = getattr(fact, "proposition", None)
    if prop is None:
        return ""
    pred = str(getattr(prop, "predicate", "")).replace("_", " ").lower()
    obj = getattr(prop, "object", None)
    val = getattr(obj, "value", None)
    if val is None:
        val = getattr(obj, "entity_id", None)
    return f"{pred}: {val}" if val not in (None, "") else ""


def compile_visual_context(
    *,
    target_kind: str,
    target_id: str,
    style: VisualStyle,
    branch_id: str | None = None,
    story_time: int | None = None,
    include_secrets: bool = False,
    entities: Sequence[Any] = (),
    facts: Sequence[Any] = (),
    scene_title: str = "",
    scene_summary: str = "",
    reference_asset_ids: Sequence[str] = (),
    adapters: Sequence[LoraAdapter] = (),
    extra_prompt: str = "",
    task: str = "portrait",
) -> VisualContextManifest:
    """Compile an explainable, secrecy-respecting visual prompt and LoRA/slot manifest."""
    facts_used: list[str] = []
    secrets_excluded = 0
    prompt_parts: list[str] = []
    entity_ids = [str(getattr(e, "id", "")) for e in entities if getattr(e, "id", "")]

    if scene_title:
        prompt_parts.append(scene_title)
    if scene_summary:
        prompt_parts.append(scene_summary[:300])

    for ent in entities:
        name = str(getattr(ent, "name", ""))
        etype = str(getattr(ent, "type", ""))
        if name:
            prompt_parts.append(f"{name} ({etype})" if etype else name)
        attrs = getattr(ent, "attributes", None) or {}
        for k, v in attrs.items():
            if str(k).startswith("_") or v in (None, "", [], {}):
                continue
            facts_used.append(f"{k}: {v}")
            prompt_parts.append(f"{k} {v}")

    for fact in facts:
        if not fact_active_at(fact, story_time):
            continue
        vis = getattr(fact, "visibility", None)
        is_secret = vis == FactVisibility.SECRET or str(vis) == FactVisibility.SECRET.value
        if is_secret and not include_secrets:
            secrets_excluded += 1
            continue
        line = _fact_text(fact)
        if line:
            facts_used.append(line)
            prompt_parts.append(line)

    matched_loras = select_active_loras(
        adapters,
        base_checkpoint=style.base_checkpoint,
        entity_ids=entity_ids,
        branch_id=branch_id,
        story_time=story_time,
        style_lora_id=style.style_lora_id,
    )
    for lora in matched_loras:
        if lora.trigger_word:
            prompt_parts.append(lora.trigger_word)

    if extra_prompt.strip():
        prompt_parts.append(extra_prompt.strip())

    # Composition slots for multi-LoRA scene_compose (Slice 2E ready).
    slots: list[dict[str, Any]] = []
    if task == "scene_compose":
        char_entities = [e for e in entities if str(getattr(e, "type", "")) == "Character"]
        loc_entities = [e for e in entities if str(getattr(e, "type", "")) == "Location"]
        prop_entities = [e for e in entities if str(getattr(e, "type", "")) == "Object"]
        lora_by_entity = {a.entity_id: a for a in matched_loras if a.entity_id}
        regions = [(0.0, 0.0, 0.5, 1.0), (0.5, 0.0, 0.5, 1.0)]
        for idx, char in enumerate(char_entities):
            cid = str(getattr(char, "id", ""))
            adapter = lora_by_entity.get(cid)
            if idx < 2 and adapter is not None:
                slots.append(
                    {
                        "slot": "left" if idx == 0 else "right",
                        "entity_id": cid,
                        "lora_id": adapter.id,
                        "lora_name": adapter.name,
                        "lora_strength": adapter.default_strength,
                        "region": list(regions[idx]),
                        "conditioning_mode": "lora",
                    }
                )
            else:
                slots.append(
                    {
                        "slot": f"reference_{idx + 1}",
                        "entity_id": cid,
                        "lora_id": None,
                        "lora_name": None,
                        "lora_strength": 0.0,
                        "region": None,
                        "conditioning_mode": "reference",
                    }
                )
        if loc_entities:
            lid = str(getattr(loc_entities[0], "id", ""))
            adapter = lora_by_entity.get(lid)
            slots.append(
                {
                    "slot": "background",
                    "entity_id": lid,
                    "lora_id": adapter.id if adapter else None,
                    "lora_name": adapter.name if adapter else None,
                    "lora_strength": adapter.default_strength if adapter else 0.0,
                    "region": [0.0, 0.0, 1.0, 1.0],
                    "conditioning_mode": "lora" if adapter else "prompt",
                }
            )
        for prop in prop_entities:
            pid = str(getattr(prop, "id", ""))
            adapter = lora_by_entity.get(pid)
            slots.append(
                {
                    "slot": f"prop_{pid[:8]}",
                    "entity_id": pid,
                    "lora_id": adapter.id if adapter else None,
                    "lora_name": adapter.name if adapter else None,
                    "lora_strength": adapter.default_strength if adapter else 0.0,
                    "region": None,
                    "conditioning_mode": "lora" if adapter else "reference",
                }
            )
        style_loras = [a for a in matched_loras if a.scope_kind is LoraScopeKind.STYLE]
        if style_loras:
            sl = style_loras[0]
            slots.append(
                {
                    "slot": "global",
                    "entity_id": None,
                    "lora_id": sl.id,
                    "lora_name": sl.name,
                    "lora_strength": sl.default_strength,
                    "region": [0.0, 0.0, 1.0, 1.0],
                    "conditioning_mode": "lora",
                }
            )

    return VisualContextManifest(
        target_kind=target_kind,
        target_id=target_id,
        branch_id=branch_id,
        story_time=story_time,
        theme_id=style.theme_id.value,
        base_checkpoint=style.base_checkpoint,
        prompt=", ".join(p for p in prompt_parts if p) or "fictional illustration",
        negative_prompt=style.negative_guidance,
        facts_used=tuple(facts_used),
        secrets_excluded=secrets_excluded,
        secrets_included=bool(include_secrets),
        reference_asset_ids=tuple(dict.fromkeys(reference_asset_ids)),
        loras_used=tuple(
            {
                "id": a.id,
                "name": a.name,
                "trigger_word": a.trigger_word,
                "scope_kind": a.scope_kind.value,
                "strength": a.default_strength,
                "branch_id": a.branch_id,
                "applies_from": a.applies_from,
                "applies_until": a.applies_until,
            }
            for a in matched_loras
        ),
        composition_slots=tuple(slots),
    )


__all__ = ["compile_visual_context", "fact_active_at", "select_active_loras"]
