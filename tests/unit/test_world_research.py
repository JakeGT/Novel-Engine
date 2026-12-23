"""Unit tests for Real-World Research & Parallel Worldbuilding domain & open-data adapter (ADR-032, WLD-001)."""

from __future__ import annotations

import json

import httpx
import pytest

from backend.adapters.world_open_data import (
    POLITE_USER_AGENT,
    FakeWorldOpenDataAdapter,
    HttpWorldOpenDataAdapter,
)
from backend.domain.errors import ValidationError
from backend.domain.world_research import (
    ParallelismMode,
    build_drilldown_query,
    estimate_travel_duration,
    haversine_km,
    normalize_coordinates,
)

pytestmark = pytest.mark.unit


def test_haversine_and_travel_duration() -> None:
    # Exeter Cathedral Close to Exeter Quay is ~0.53 km crow-flies
    km = haversine_km(50.7225, -3.5299, 50.7181, -3.5326)
    assert 0.45 <= km <= 0.65

    # Exeter to Bristol is ~104-110 km
    exeter_bristol = haversine_km(50.7236, -3.5275, 51.4545, -2.5879)
    assert 100.0 <= exeter_bristol <= 115.0

    walk_min, walk_hr = estimate_travel_duration(4.0, mode="walking", story_unit="hour")
    coach_min, coach_hr = estimate_travel_duration(4.0, mode="coach", story_unit="hour")
    rail_min, rail_day = estimate_travel_duration(55.0, mode="rail", story_unit="day")
    assert walk_min > coach_min > 0
    assert walk_hr > coach_hr > 0
    assert rail_min > 0
    assert 0.04 <= rail_day <= 0.12

    zero_min, zero_amt = estimate_travel_duration(0.0, mode="walking", story_unit="hour")
    assert zero_min == 0.0 and zero_amt == 0.0


def test_normalize_coordinates_real_world_vs_fictional_parallel() -> None:
    pts = [
        ("north", 50.730, -3.530),
        ("south", 50.710, -3.530),
        ("east", 50.720, -3.515),
        ("west", 50.720, -3.545),
    ]
    real = normalize_coordinates(pts, parallelism_mode=ParallelismMode.REAL_WORLD)
    assert len(real) == 4
    # North should have smaller y (top of SVG) than south
    assert real["north"][1] < real["south"][1]
    assert real["west"][0] < real["east"][0]
    for x, y in real.values():
        assert 0.06 <= x <= 0.94
        assert 0.06 <= y <= 0.94

    # Fictional parallel rotates/jitters deterministically with seed
    f1 = normalize_coordinates(
        pts, parallelism_mode=ParallelismMode.FICTIONAL_PARALLEL, jitter_seed="story:1"
    )
    f2 = normalize_coordinates(
        pts, parallelism_mode=ParallelismMode.FICTIONAL_PARALLEL, jitter_seed="story:1"
    )
    assert f1 == f2
    assert f1 != real


def test_build_drilldown_query_strips_story_marks_and_secrets() -> None:
    query = build_drilldown_query(
        "Exeter Quay",
        "1840s wool warehouses where @MaraVoss hid [[The Crimson Ledger]] and Lord Malcor poisoned the well",
        forbidden_terms=[
            "MaraVoss",
            "The Crimson Ledger",
            "Lord Malcor",
            "poisoned the well",
            "Redwater Quay",
        ],
    )
    assert query.startswith("Exeter Quay")
    assert "Mara" not in query
    assert "Crimson" not in query
    assert "Malcor" not in query
    assert "poisoned" not in query
    assert "[[" not in query
    assert "@" not in query

    with pytest.raises(ValidationError):
        build_drilldown_query("   ", "harbour")


@pytest.mark.asyncio
async def test_fake_open_data_adapter_exeter_and_bristol() -> None:
    adapter = FakeWorldOpenDataAdapter()
    exeter = await adapter.lookup_place("Exeter, Devon")
    assert exeter and exeter[0].name == "Exeter"
    wiki = await adapter.wikipedia_summary("Exeter")
    assert wiki is not None and "River Exe" in wiki.extract
    landmarks = await adapter.overpass_landmarks(exeter[0].lat, exeter[0].lon)
    assert any(lm.name == "Exeter Quay" for lm in landmarks)

    bristol = await adapter.lookup_place("Bristol, UK")
    assert bristol and bristol[0].name == "Bristol"
    bristol_landmarks = await adapter.overpass_landmarks(bristol[0].lat, bristol[0].lon)
    assert any(lm.name == "Floating Harbour" for lm in bristol_landmarks)


@pytest.mark.asyncio
async def test_http_open_data_adapter_sends_polite_user_agent_and_parses() -> None:
    seen_ua: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_ua.append(request.headers.get("user-agent", ""))
        url = str(request.url)
        if "nominatim.openstreetmap.org" in url:
            return httpx.Response(
                200,
                json=[
                    {
                        "name": "Exeter",
                        "display_name": "Exeter, Devon, England",
                        "type": "city",
                        "lat": "50.7236",
                        "lon": "-3.5275",
                        "osm_type": "relation",
                        "osm_id": 167505,
                        "extratags": {"wikidata": "Q134672"},
                    }
                ],
            )
        if "en.wikipedia.org" in url:
            return httpx.Response(
                200,
                json={
                    "title": "Exeter",
                    "extract": "Exeter is a cathedral city on the River Exe.",
                    "wikibase_item": "Q134672",
                    "description": "Cathedral city",
                    "content_urls": {"desktop": {"page": "https://en.wikipedia.org/wiki/Exeter"}},
                },
            )
        if "overpass-api.de" in url:
            return httpx.Response(
                200,
                json={
                    "elements": [
                        {
                            "type": "way",
                            "id": 10102,
                            "center": {"lat": 50.7181, "lon": -3.5326},
                            "tags": {"name": "Exeter Quay", "historic": "harbor"},
                        }
                    ]
                },
            )
        return httpx.Response(404, json={})

    adapter = HttpWorldOpenDataAdapter(
        transport=httpx.MockTransport(handler),
        allow_private=True,
    )
    places = await adapter.lookup_place("Exeter, Devon")
    assert len(places) == 1
    assert places[0].wikidata_id == "Q134672"
    wiki = await adapter.wikipedia_summary("Exeter")
    assert wiki is not None and "River Exe" in wiki.extract
    lms = await adapter.overpass_landmarks(50.7236, -3.5275)
    assert len(lms) == 1 and lms[0].name == "Exeter Quay"
    assert all(ua == POLITE_USER_AGENT for ua in seen_ua)
    assert json.dumps([p.name for p in places]) == '["Exeter"]'
