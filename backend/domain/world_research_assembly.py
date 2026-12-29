"""Pure dossier assembly, real-name scrubbing, and leak-detection helpers (ADR-032, WLD-001)."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from backend.domain.world_research import (
    MAX_DOSSIER_CITATIONS,
    MAX_DOSSIER_CULTURE_NOTES,
    MAX_DOSSIER_DISTANCES,
    MAX_DOSSIER_EVENTS,
    MAX_DOSSIER_FACTIONS,
    MAX_DOSSIER_PLACES,
    DossierCitation,
    DossierCultureNote,
    DossierDistance,
    DossierEvent,
    DossierFaction,
    DossierPlace,
    ParallelismMode,
    SourceReliabilityTier,
    SynthesizedWorldDossier,
    TravelMode,
    VisualCues,
    WorldDossierContent,
    WorldResearchDossier,
    estimate_travel_duration,
    haversine_km,
    is_safe_http_url,
    normalize_coordinates,
    slug_key,
)


class _GeoRecord(Protocol):
    name: str
    kind: str
    lat: float
    lon: float
    osm_id: str | None
    wikidata_id: str | None
    url: str


class _LandmarkRecord(_GeoRecord, Protocol):
    description: str


def _cap(text: str, limit: int) -> str:
    return text.strip()[:limit]


_TRAVEL_MODES: dict[str, TravelMode] = {
    "walking": "walking",
    "coach": "coach",
    "rail": "rail",
    "car": "car",
}


def _normalize_travel_mode(raw: str) -> TravelMode:
    return _TRAVEL_MODES.get(raw.strip().lower(), "walking")


def collect_real_names(dossier: WorldResearchDossier) -> list[str]:
    """Collect every real-world name and anchor segment associated with a dossier."""
    seen: set[str] = set()
    names: list[str] = []

    def _add(raw: str) -> None:
        cleaned = raw.strip()
        if len(cleaned) >= 3 and cleaned.lower() not in seen:
            seen.add(cleaned.lower())
            names.append(cleaned)

    for seg in dossier.anchor_query.split(","):
        _add(seg)
    for place in dossier.content.places:
        _add(place.real_world_name)
    for faction in dossier.content.factions:
        _add(faction.real_world_name)
    for event in dossier.content.events:
        _add(event.real_world_name)
    return names


def build_real_to_fictional_map(dossier: WorldResearchDossier) -> dict[str, str]:
    """Map lowercased real-world names to safe fictional replacements where distinct."""
    mapping: dict[str, str] = {}
    for place in dossier.content.places:
        real = place.real_world_name.strip()
        fict = place.fictional_name.strip()
        if real and fict and real.lower() != fict.lower() and real.lower() not in fict.lower():
            mapping[real.lower()] = fict
    for faction in dossier.content.factions:
        real = faction.real_world_name.strip()
        fict = faction.fictional_name.strip()
        if real and fict and real.lower() != fict.lower() and real.lower() not in fict.lower():
            mapping[real.lower()] = fict
    for event in dossier.content.events:
        real = event.real_world_name.strip()
        fict = event.fictional_name.strip()
        if real and fict and real.lower() != fict.lower() and real.lower() not in fict.lower():
            mapping[real.lower()] = fict
    return mapping


def scrub_real_names(
    text: str,
    real_names: Sequence[str],
    *,
    replacements: Mapping[str, str] | None = None,
) -> str:
    """Defense-in-depth scrub preventing real-world names from entering fictionalized canon."""
    out = text
    rep_map = replacements or {}
    for name in sorted(
        {n.strip() for n in real_names if len(n.strip()) >= 3}, key=len, reverse=True
    ):
        replacement = rep_map.get(name.lower(), "the city")
        out = re.sub(
            rf"\b{re.escape(name)}\b",
            _const_sub(replacement),
            out,
            flags=re.IGNORECASE,
        )
    return out


def _const_sub(value: str) -> Any:
    def _replace(_m: re.Match[str]) -> str:
        return value

    return _replace


def find_real_name_leak(candidate: str, real_names: Sequence[str]) -> str | None:
    """Return the first real-world name found inside ``candidate`` (word-boundary), else None."""
    text = candidate.strip()
    if not text:
        return None
    for name in sorted(
        {n.strip() for n in real_names if len(n.strip()) >= 3}, key=len, reverse=True
    ):
        if re.search(rf"\b{re.escape(name)}\b", text, flags=re.IGNORECASE):
            return name
    return None


def _filter_source_urls(
    raw_urls: Sequence[str], seen_urls: set[str], extra_url: str | None = None
) -> list[str]:
    out: list[str] = []
    for raw in raw_urls:
        cleaned = str(raw).strip()
        if (
            cleaned
            and is_safe_http_url(cleaned)
            and (not seen_urls or cleaned in seen_urls)
            and cleaned not in out
        ):
            out.append(cleaned)
        if len(out) >= 8:
            break
    if extra_url and is_safe_http_url(extra_url) and extra_url not in out and len(out) < 8:
        out.append(extra_url)
    return out


def assemble_dossier_content(
    *,
    dossier: WorldResearchDossier,
    primary_geo: _GeoRecord | None,
    wiki: Any,
    landmarks: Sequence[_LandmarkRecord],
    synthesized: SynthesizedWorldDossier,
    citations: list[DossierCitation],
    notices: list[str],
    travel_mode: str,
    story_unit: str,
    seen_urls: set[str] | None = None,
) -> WorldDossierContent:
    """Merge open-data coordinates, bounded LLM output, schematic layout, and travel times."""
    valid_urls = seen_urls if seen_urls is not None else {c.url for c in citations}
    safe_mode = _normalize_travel_mode(travel_mode)
    is_real_world = dossier.parallelism_mode is ParallelismMode.REAL_WORLD

    geo_by_name: dict[str, _GeoRecord] = {}
    if primary_geo is not None:
        geo_by_name[primary_geo.name.lower()] = primary_geo
    for lm in landmarks:
        geo_by_name[lm.name.lower()] = lm

    places: list[DossierPlace] = []
    used_keys: set[str] = set()
    place_key_remap: dict[str, str] = {}

    def _unique_key(raw: str, fallback: str) -> str:
        base = slug_key(raw, fallback)
        k = base
        i = 2
        while k in used_keys:
            k = f"{base}_{i}"
            i += 1
        used_keys.add(k)
        return k[:120]

    for sp in synthesized.places:
        if len(places) >= MAX_DOSSIER_PLACES:
            break
        real_name = _cap(sp.real_world_name, 200)
        if not real_name:
            continue
        fictional_name = real_name if is_real_world else (_cap(sp.fictional_name, 200) or real_name)
        geo = geo_by_name.get(real_name.lower())
        raw_key = sp.key.strip()
        key = _unique_key(raw_key or fictional_name, "place")
        if raw_key:
            place_key_remap[raw_key] = key
            place_key_remap[slug_key(raw_key, "place")] = key
        place_key_remap[key] = key
        geo_url = geo.url if geo is not None and geo.url else None
        urls = _filter_source_urls(
            sp.source_urls,
            valid_urls,
            extra_url=geo_url,
        )
        places.append(
            DossierPlace(
                key=key,
                real_world_name=real_name,
                fictional_name=fictional_name,
                kind=_cap(sp.kind or (geo.kind if geo is not None else "district"), 60)
                or "district",
                entity_type="Location",
                summary=_cap(sp.summary, 1200),
                atmosphere=_cap(sp.atmosphere, 800),
                architecture=_cap(sp.architecture, 800),
                osm_id=geo.osm_id if geo is not None else None,
                wikidata_id=geo.wikidata_id if geo is not None else None,
                lat=geo.lat if geo is not None else None,
                lon=geo.lon if geo is not None else None,
                reliability_tier=sp.reliability_tier,
                source_urls=urls,
                adaptation_notes=_cap(sp.adaptation_notes, 800),
                selected=True,
            )
        )

    # Backfill open-data landmarks omitted by the model.
    # In parallel/inspiration modes, keep them UNSELECTED with a neutral placeholder name
    # so real landmark names can never silently leak into Canon.
    known_real = {p.real_world_name.lower() for p in places}
    backfill_names = [
        seg.strip() for seg in dossier.anchor_query.split(",") if len(seg.strip()) >= 3
    ]
    backfill_names.extend(lm.name for lm in landmarks)
    for idx, lm in enumerate(landmarks, start=1):
        if len(places) >= MAX_DOSSIER_PLACES:
            break
        if lm.name.lower() in known_real:
            continue
        key = _unique_key(lm.name if is_real_world else f"unadapted_{lm.kind}_{idx}", "landmark")
        if is_real_world:
            fictional = _cap(lm.name, 200)
            summary = _cap(
                lm.description or f"{lm.kind.title()} near {dossier.anchor_query}.", 1200
            )
            selected = True
            adaptation_notes = ""
        else:
            fictional = _cap(f"Unadapted {lm.kind.replace('_', ' ')} #{idx}", 200)
            raw_desc = lm.description or f"{lm.kind.title()} in the parallel setting."
            summary = _cap(scrub_real_names(raw_desc, backfill_names), 1200)
            selected = False
            adaptation_notes = _cap(
                f"Open-data landmark from {lm.name}; rename and tick to include in canon.",
                800,
            )
        places.append(
            DossierPlace(
                key=key,
                real_world_name=_cap(lm.name, 200),
                fictional_name=fictional,
                kind=_cap(lm.kind, 60) or "landmark",
                entity_type="Location",
                summary=summary,
                osm_id=lm.osm_id,
                wikidata_id=lm.wikidata_id,
                lat=lm.lat,
                lon=lm.lon,
                reliability_tier=SourceReliabilityTier.GAZETTEER,
                source_urls=_filter_source_urls([lm.url] if lm.url else [], valid_urls),
                adaptation_notes=adaptation_notes,
                selected=selected,
            )
        )
        known_real.add(lm.name.lower())

    coord_points = [
        (p.key, p.lat, p.lon) for p in places if p.lat is not None and p.lon is not None
    ]
    normalized = normalize_coordinates(
        coord_points,
        parallelism_mode=dossier.parallelism_mode,
        jitter_seed=f"{dossier.project_id}:{dossier.id}",
    )
    for p in places:
        if p.key in normalized:
            p.norm_x, p.norm_y = normalized[p.key]

    # Prefer selected geolocated places first when computing the bounded pairwise travel graph.
    geo_places = sorted(
        [p for p in places if p.lat is not None and p.lon is not None],
        key=lambda p: (not p.selected,),
    )[:8]
    distances: list[DossierDistance] = []
    for idx, a in enumerate(geo_places):
        for b in geo_places[idx + 1 :]:
            if len(distances) >= MAX_DOSSIER_DISTANCES:
                break
            if a.lat is None or a.lon is None or b.lat is None or b.lon is None:
                continue
            km = haversine_km(a.lat, a.lon, b.lat, b.lon)
            mins, amount = estimate_travel_duration(km, mode=safe_mode, story_unit=story_unit)
            distances.append(
                DossierDistance(
                    from_key=a.key,
                    to_key=b.key,
                    distance_km=km,
                    mode=safe_mode,
                    estimated_minutes=mins,
                    story_amount=amount,
                    story_unit=_cap(story_unit, 40) or "hour",
                    reliability_tier=SourceReliabilityTier.GAZETTEER,
                    selected=a.selected and b.selected,
                )
            )

    factions: list[DossierFaction] = []
    for sf in synthesized.factions:
        if len(factions) >= MAX_DOSSIER_FACTIONS:
            break
        real_name = _cap(sf.real_world_name, 200)
        if not real_name:
            continue
        fictional_name = real_name if is_real_world else (_cap(sf.fictional_name, 200) or real_name)
        raw_home = (sf.home_place_key or "").strip()
        mapped_home = (
            place_key_remap.get(raw_home) or place_key_remap.get(slug_key(raw_home, "place"))
            if raw_home
            else None
        )
        factions.append(
            DossierFaction(
                key=_unique_key(sf.key or fictional_name, "faction"),
                real_world_name=real_name,
                fictional_name=fictional_name,
                kind=_cap(sf.kind or "institution", 60) or "institution",
                summary=_cap(sf.summary, 1200),
                home_place_key=mapped_home,
                reliability_tier=sf.reliability_tier,
                source_urls=_filter_source_urls(sf.source_urls, valid_urls),
                adaptation_notes=_cap(sf.adaptation_notes, 800),
                selected=True,
            )
        )

    events: list[DossierEvent] = []
    for se in synthesized.events:
        if len(events) >= MAX_DOSSIER_EVENTS:
            break
        real_name = _cap(se.real_world_name, 200)
        if not real_name:
            continue
        fictional_name = real_name if is_real_world else (_cap(se.fictional_name, 200) or real_name)
        remapped_places: list[str] = []
        for raw_pk in se.place_keys:
            pk = raw_pk.strip()
            mapped = place_key_remap.get(pk) or place_key_remap.get(slug_key(pk, "place"))
            if mapped and mapped not in remapped_places:
                remapped_places.append(mapped)
            if len(remapped_places) >= 8:
                break
        events.append(
            DossierEvent(
                key=_unique_key(se.key or fictional_name, "event"),
                real_world_name=real_name,
                fictional_name=fictional_name,
                era_label=_cap(se.era_label, 120),
                summary=_cap(se.summary, 1200),
                place_keys=remapped_places,
                reliability_tier=se.reliability_tier,
                source_urls=_filter_source_urls(se.source_urls, valid_urls),
                selected=True,
            )
        )

    culture_notes: list[DossierCultureNote] = []
    for sc in synthesized.culture_notes:
        if len(culture_notes) >= MAX_DOSSIER_CULTURE_NOTES:
            break
        title = _cap(sc.title, 200)
        if not title:
            continue
        culture_notes.append(
            DossierCultureNote(
                key=_unique_key(sc.key or title, "note"),
                title=title,
                category=_cap(sc.category or "atmosphere", 60) or "atmosphere",
                content=_cap(sc.content, 1600),
                reliability_tier=sc.reliability_tier,
                source_urls=_filter_source_urls(sc.source_urls, valid_urls),
                selected=True,
            )
        )

    summary = _cap(synthesized.summary, 2400)
    if not summary:
        if is_real_world and wiki is not None:
            summary = _cap(wiki.extract, 600)
        else:
            summary = _cap(
                f"Parallel setting dossier adapted for {dossier.era_genre_brief or 'the story'} "
                f"with {len(places)} mapped locations and {len(distances)} travel links.",
                2400,
            )

    raw_cues = synthesized.visual_cues
    visual_cues = VisualCues(
        architecture=_cap(raw_cues.architecture, 800),
        climate_and_light=_cap(raw_cues.climate_and_light, 600),
        palette_and_materials=_cap(raw_cues.palette_and_materials, 600),
        avoid_cues=_cap(raw_cues.avoid_cues, 600),
        prompt_seeds=[_cap(s, 600) for s in raw_cues.prompt_seeds if s.strip()][:12],
    )
    if not visual_cues.architecture and not visual_cues.prompt_seeds:
        selected_places = [p for p in places if p.selected]
        visual_cues = VisualCues(
            architecture="Historic stone, timber-framed, and waterfront civic architecture.",
            climate_and_light="Overcast maritime light, river mist at dawn, wet cobbles.",
            palette_and_materials="Red sandstone, weathered slate, dark oak, lime plaster.",
            avoid_cues="modern neon signage, contemporary cars, plastic billboards",
            prompt_seeds=[
                _cap(f"Establishing landscape of {p.fictional_name}: {p.summary or p.kind}", 600)
                for p in selected_places[:3]
            ],
        )

    return WorldDossierContent(
        summary=summary,
        places=places,
        factions=factions,
        events=events,
        distances=distances,
        culture_notes=culture_notes,
        citations=citations[:MAX_DOSSIER_CITATIONS],
        manual_excerpts=list(dossier.content.manual_excerpts),
        visual_cues=visual_cues,
        notices=[_cap(n, 400) for n in notices if n.strip()][:20],
    )


__all__ = [
    "assemble_dossier_content",
    "build_real_to_fictional_map",
    "collect_real_names",
    "find_real_name_leak",
    "scrub_real_names",
]
