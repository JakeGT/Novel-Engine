"""Canon review seeding and visual style seeding collaborators for World Research (ADR-032)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from typing import Any

from backend.adapters.system import uuid7
from backend.domain.canon.ids import format_canon_id
from backend.domain.canon.propositions import EntityRefObject, Proposition
from backend.domain.canon.revisions import OriginKind
from backend.domain.continuity import HowLong, TravelTime
from backend.domain.delegation import VIA_WEB
from backend.domain.errors import CapabilityUnavailableError, ValidationError
from backend.domain.identity import AccessScope, utcnow
from backend.domain.operations import AssertFactOp, CanonOperation, CreateEntityOp, CreateEventOp
from backend.domain.visuals import ThemeId, VisualStyle
from backend.domain.world_research import (
    DossierStatus,
    ParallelismMode,
    WorldParallelMapping,
    WorldResearchDossier,
    estimate_travel_duration,
    is_safe_http_url,
)
from backend.domain.world_research_assembly import (
    build_real_to_fictional_map,
    collect_real_names,
    find_real_name_leak,
    scrub_real_names,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SeedReviewResult:
    dossier_id: str
    proposal_id: str
    via: str
    status: str
    operations_count: int
    notes_saved: int
    mappings_saved: int
    travel_times_applied: int
    suggested_travel_times: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class SeedVisualsResult:
    dossier_id: str
    style: VisualStyle
    prompt_seeds: tuple[str, ...]


def _require_seedable(dossier: WorldResearchDossier) -> None:
    if dossier.status not in (DossierStatus.DRAFT, DossierStatus.SEEDED):
        raise ValidationError(
            "Wait until this dossier finishes drafting before sending its entries to review or visuals."
        )


async def seed_dossier_to_review(
    *,
    scope: AccessScope,
    workspace_id: str,
    project_id: str,
    dossier: WorldResearchDossier,
    branch_id: str | None,
    working_branch_id: str,
    store: Any,
    reader: Any,
    mutations: Any,
    research: Any = None,
    story_time: Any = None,
    include_events: bool = True,
    include_distances: bool = True,
) -> SeedReviewResult:
    """Emit one batched VIA_WEB review proposal, deduplicated ResearchNotes, and parallel mappings."""
    _require_seedable(dossier)

    head = await reader.get_head(
        workspace_id=workspace_id, project_id=project_id, branch_id=working_branch_id
    )
    existing_entities = {
        e.id
        for e in await reader.list_entities(
            workspace_id=workspace_id, project_id=project_id, limit=5000
        )
        if e.is_active
    }
    existing_mappings = {
        m.canon_entity_id: m
        for m in await store.list_mappings(
            workspace_id, project_id, branch_id=branch_id, dossier_id=dossier.id
        )
    }

    is_fictional = dossier.parallelism_mode in (
        ParallelismMode.FICTIONAL_PARALLEL,
        ParallelismMode.LOOSE_INSPIRATION,
    )
    real_names = collect_real_names(dossier)
    replacements = build_real_to_fictional_map(dossier) if is_fictional else {}

    def _safe_text(val: str) -> str:
        return scrub_real_names(val, real_names, replacements=replacements) if is_fictional else val

    def _assert_no_real_name_leak(display_name: str, item_real_name: str) -> None:
        if not is_fictional:
            return
        check_names = [*real_names, item_real_name]
        leaked = find_real_name_leak(display_name, check_names)
        if leaked is not None:
            raise ValidationError(
                f"Rename '{display_name}' before sending to review — it still contains the "
                f"real-world name '{leaked}'."
            )

    operations: list[CanonOperation] = []
    place_entity_ids: dict[str, str] = {}
    new_mappings: list[WorldParallelMapping] = []
    updated_content = dossier.content.model_copy(deep=True)
    now = utcnow()

    for place in updated_content.places:
        if not place.selected:
            continue
        display_name = (
            place.real_world_name
            if dossier.parallelism_mode is ParallelismMode.REAL_WORLD
            else place.fictional_name
        ).strip()
        if not display_name:
            continue
        _assert_no_real_name_leak(display_name, place.real_world_name)
        entity_id = place.canon_entity_id or format_canon_id("entity", str(uuid7()))
        place.canon_entity_id = entity_id
        place_entity_ids[place.key] = entity_id
        if entity_id not in existing_entities:
            attrs: dict[str, Any] = {
                "kind": place.kind,
                "description": _safe_text(place.summary or f"{place.kind.title()} in the setting."),
                "reliability_tier": place.reliability_tier.value,
            }
            if place.atmosphere:
                attrs["atmosphere"] = _safe_text(place.atmosphere)
            if place.architecture:
                attrs["architecture"] = _safe_text(place.architecture)
            operations.append(
                CreateEntityOp(
                    id=entity_id,
                    type="Location",
                    name=display_name,
                    attributes=attrs,
                )
            )
        prev = existing_mappings.get(entity_id)
        new_mappings.append(
            WorldParallelMapping(
                workspace_id=workspace_id,
                project_id=project_id,
                id=prev.id if prev is not None else f"wpm_{uuid7()}",
                branch_id=branch_id,
                dossier_id=dossier.id,
                canon_entity_id=entity_id,
                fictional_name=display_name,
                real_world_name=place.real_world_name,
                real_world_kind=place.kind,
                osm_id=place.osm_id,
                wikidata_id=place.wikidata_id,
                lat=place.lat,
                lon=place.lon,
                norm_x=place.norm_x,
                norm_y=place.norm_y,
                adaptation_notes=place.adaptation_notes,
                created_at=prev.created_at if prev is not None else now,
                updated_at=now,
            )
        )

    for faction in updated_content.factions:
        if not faction.selected:
            continue
        display_name = (
            faction.real_world_name
            if dossier.parallelism_mode is ParallelismMode.REAL_WORLD
            else faction.fictional_name
        ).strip()
        if not display_name:
            continue
        _assert_no_real_name_leak(display_name, faction.real_world_name)
        entity_id = faction.canon_entity_id or format_canon_id("entity", str(uuid7()))
        faction.canon_entity_id = entity_id
        if entity_id not in existing_entities:
            attrs = {
                "kind": faction.kind,
                "description": _safe_text(faction.summary or f"{faction.kind.title()}."),
                "reliability_tier": faction.reliability_tier.value,
            }
            operations.append(
                CreateEntityOp(
                    id=entity_id,
                    type="Faction",
                    name=display_name,
                    attributes=attrs,
                )
            )
            if faction.home_place_key and faction.home_place_key in place_entity_ids:
                operations.append(
                    AssertFactOp(
                        id=format_canon_id("fact", str(uuid7())),
                        proposition=Proposition(
                            subject_id=entity_id,
                            predicate="LOCATED_AT",
                            object=EntityRefObject(
                                entity_id=place_entity_ids[faction.home_place_key],
                                project_id=project_id,
                            ),
                        ),
                        why=f"Seeded from world dossier ({VIA_WEB})",
                    )
                )
        prev = existing_mappings.get(entity_id)
        new_mappings.append(
            WorldParallelMapping(
                workspace_id=workspace_id,
                project_id=project_id,
                id=prev.id if prev is not None else f"wpm_{uuid7()}",
                branch_id=branch_id,
                dossier_id=dossier.id,
                canon_entity_id=entity_id,
                fictional_name=display_name,
                real_world_name=faction.real_world_name,
                real_world_kind=faction.kind,
                wikidata_id=faction.wikidata_id,
                adaptation_notes=faction.adaptation_notes,
                created_at=prev.created_at if prev is not None else now,
                updated_at=now,
            )
        )

    if include_events:
        for ev in updated_content.events:
            if not ev.selected:
                continue
            ev_name = (
                ev.real_world_name
                if dossier.parallelism_mode is ParallelismMode.REAL_WORLD
                else ev.fictional_name
            ).strip()
            if not ev_name:
                continue
            _assert_no_real_name_leak(ev_name, ev.real_world_name)
            loc_ids = [place_entity_ids[k] for k in ev.place_keys if k in place_entity_ids]
            era_label = _safe_text(ev.era_label).strip() if ev.era_label else ""
            operations.append(
                CreateEventOp(
                    id=format_canon_id("event", str(uuid7())),
                    kind="historical",
                    name=ev_name,
                    location_ids=loc_ids,
                    world_position=era_label or None,
                )
            )

    if not operations and not new_mappings:
        raise ValidationError(
            "Select at least one place, faction, or event before sending to review."
        )

    proposal_id = dossier.proposal_id or ""
    proposal_status = "already_in_canon"
    if operations:
        proposal = await mutations.propose(
            scope,
            workspace_id=workspace_id,
            project_id=project_id,
            operations=operations,
            expected_head=head,
            origin=OriginKind.MODEL.value,
        )
        reason = (
            f"World research dossier seed ({VIA_WEB}): "
            f"{'real-world' if not is_fictional else 'adapted parallel'} batch ({len(operations)} changes)"
        )
        proposal = await mutations.submit(scope, proposal.id, reason)
        # Explicitly run delegation evaluation with VIA_WEB — guaranteed to refuse auto-keep (ADR-027/032).
        proposal = await mutations.keep_if_allowed(scope, proposal, via=VIA_WEB)
        proposal_id = proposal.id
        proposal_status = proposal.status.value

    # Save cited ResearchNotes (only http/https URLs, deduplicated per dossier + URL)
    notes_saved = 0
    if research is not None:
        existing_note_urls: set[str] = set()
        try:
            existing_notes = await research.list_notes(scope, workspace_id, project_id, limit=200)
            existing_note_urls = {
                n.url
                for n in existing_notes
                if n.target_kind == "dossier" and n.target_id == dossier.id
            }
        except Exception:
            logger.warning(
                "world_research.list_existing_notes_failed",
                extra={"dossier_id": dossier.id},
                exc_info=True,
            )
            existing_note_urls = set()
        for cit in updated_content.citations[:20]:
            if not is_safe_http_url(cit.url) or cit.url in existing_note_urls:
                continue
            try:
                await research.save_note(
                    scope,
                    workspace_id,
                    project_id,
                    query=dossier.anchor_query,
                    url=cit.url,
                    title=cit.title,
                    excerpt=cit.excerpt or f"[{cit.reliability_tier.value}] {cit.title}",
                    provider=cit.provider,
                    target_kind="dossier",
                    target_id=dossier.id,
                )
                existing_note_urls.add(cit.url)
                notes_saved += 1
            except ValidationError:
                continue

    if new_mappings:
        if hasattr(store, "save_mappings"):
            await store.save_mappings(new_mappings)
        else:
            for mapping in new_mappings:
                await store.save_mapping(mapping)

    current_unit = "hour"
    if story_time is not None:
        try:
            current_unit = await story_time.unit(workspace_id, project_id)
        except Exception as error:  # noqa: BLE001 - fall back to default travel unit
            logger.warning(
                "world_research.story_unit_fallback",
                extra={"error_type": type(error).__name__},
            )
            current_unit = "hour"

    suggested_travel: list[dict[str, Any]] = []
    travel_applied = 0
    if include_distances:
        for dist in updated_content.distances:
            if not dist.selected:
                continue
            from_id = place_entity_ids.get(dist.from_key)
            to_id = place_entity_ids.get(dist.to_key)
            if not from_id or not to_id or from_id == to_id:
                continue
            mins, amount = estimate_travel_duration(
                dist.distance_km, mode=dist.mode, story_unit=current_unit
            )
            suggested_travel.append(
                {
                    "from_id": from_id,
                    "to_id": to_id,
                    "amount": amount,
                    "unit": current_unit,
                    "distance_km": dist.distance_km,
                    "mode": dist.mode,
                    "estimated_minutes": mins,
                }
            )
        # If the entities already exist in canon (e.g., re-sync after approval), apply HowLong directly.
        if story_time is not None and suggested_travel:
            try:
                applicable = [
                    row
                    for row in suggested_travel
                    if row["from_id"] in existing_entities and row["to_id"] in existing_entities
                ]
                if applicable:
                    table, ver = await story_time.how_long(scope, workspace_id, project_id)
                    merged_travel = list(table.travel)
                    existing_pairs = {(t.from_id, t.to_id) for t in merged_travel}
                    for row in applicable:
                        pair = (row["from_id"], row["to_id"])
                        if pair not in existing_pairs and (pair[1], pair[0]) not in existing_pairs:
                            merged_travel.append(
                                TravelTime(
                                    from_id=row["from_id"],
                                    to_id=row["to_id"],
                                    amount=float(row["amount"]),
                                )
                            )
                            existing_pairs.add(pair)
                            travel_applied += 1
                    if travel_applied:
                        await story_time.set_how_long(
                            scope,
                            workspace_id,
                            project_id,
                            HowLong(travel=merged_travel, lasting=list(table.lasting)),
                            ver,
                        )
            except Exception as error:  # noqa: BLE001 - deferred until canon approval
                logger.warning(
                    "world_research: deferred HowLong sync until canon approval (%s)",
                    type(error).__name__,
                    exc_info=True,
                )

    seeded = replace(
        dossier,
        status=DossierStatus.SEEDED,
        proposal_id=proposal_id or dossier.proposal_id,
        content=updated_content,
        updated_at=utcnow(),
    )
    await store.save_dossier(seeded)

    return SeedReviewResult(
        dossier_id=dossier.id,
        proposal_id=proposal_id,
        via=VIA_WEB,
        status=proposal_status,
        operations_count=len(operations),
        notes_saved=notes_saved,
        mappings_saved=len(new_mappings),
        travel_times_applied=travel_applied,
        suggested_travel_times=tuple(suggested_travel),
    )


async def seed_dossier_visuals(
    *,
    scope: AccessScope,
    workspace_id: str,
    project_id: str,
    dossier: WorldResearchDossier,
    visuals: Any,
    theme_id: ThemeId | None = None,
) -> SeedVisualsResult:
    """Seed VisualStyle cues & canon-grounded image draft prompts from researched visuals."""
    if visuals is None:
        raise CapabilityUnavailableError("Visual styles are not configured.")
    _require_seedable(dossier)

    is_fictional = dossier.parallelism_mode in (
        ParallelismMode.FICTIONAL_PARALLEL,
        ParallelismMode.LOOSE_INSPIRATION,
    )
    real_names = collect_real_names(dossier)
    replacements = build_real_to_fictional_map(dossier) if is_fictional else {}
    cues = dossier.content.visual_cues

    def _safe(text: str) -> str:
        return (
            scrub_real_names(text, real_names, replacements=replacements) if is_fictional else text
        )

    current = await visuals.get_style(scope, workspace_id, project_id)
    chosen_theme = theme_id or current.theme_id
    avoid_parts = [
        p.strip() for p in [current.negative_guidance, _safe(cues.avoid_cues)] if p and p.strip()
    ]
    merged_negative = ", ".join(dict.fromkeys(avoid_parts))[:1000]
    saved_style = await visuals.set_style(
        scope,
        workspace_id,
        project_id,
        theme_id=chosen_theme,
        base_checkpoint=current.base_checkpoint,
        seed_policy=current.seed_policy,
        negative_guidance=merged_negative,
        style_lora_id=current.style_lora_id,
    )

    style_suffix = " ".join(
        part
        for part in [
            _safe(cues.architecture),
            _safe(cues.climate_and_light),
            _safe(cues.palette_and_materials),
        ]
        if part.strip()
    ).strip()
    prompt_seeds: list[str] = [_safe(p).strip() for p in cues.prompt_seeds if p.strip()]
    if not prompt_seeds:
        for p in dossier.content.places[:4]:
            if not p.selected:
                continue
            name = (
                p.real_world_name
                if dossier.parallelism_mode is ParallelismMode.REAL_WORLD
                else p.fictional_name
            )
            desc = _safe(p.architecture or p.summary or p.kind)
            seed = f"Establishing view of {name}, {desc}".strip(", ")
            if style_suffix:
                seed = f"{seed}. {style_suffix}"
            prompt_seeds.append(seed[:600])

    return SeedVisualsResult(
        dossier_id=dossier.id,
        style=saved_style,
        prompt_seeds=tuple(prompt_seeds[:8]),
    )


__all__ = [
    "SeedReviewResult",
    "SeedVisualsResult",
    "seed_dossier_to_review",
    "seed_dossier_visuals",
]
