"""Contract & invariant tests for Real-World Research & Parallel Worldbuilding (ADR-032, WLD-001)."""

from __future__ import annotations

import pytest

from backend.domain.world_research import (
    AnachronismCheckReport,
    AnachronismIssue,
    SourceReliabilityTier,
    SynthesizedCultureNote,
    SynthesizedEvent,
    SynthesizedFaction,
    SynthesizedPlace,
    SynthesizedWorldDossier,
    VisualCues,
)
from tests.contract.test_canon_entities import _project_id, _publish_schema

pytestmark = pytest.mark.contract


def _setup_project(auth_client, fake_container) -> tuple[str, str]:
    project_id = _project_id(fake_container)
    ws_id = fake_container.settings.AUTH_LOCAL_WORKSPACE_ID
    _publish_schema(auth_client, project_id)
    return ws_id, project_id


def _exeter_parallel_dossier() -> SynthesizedWorldDossier:
    return SynthesizedWorldDossier(
        summary="A red-sandstone river port shaped by canal tolls, cathedral politics, and fog-bound lower wharves.",
        places=[
            SynthesizedPlace(
                key="redwater_quay",
                real_world_name="Exeter Quay",
                fictional_name="Redwater Quay",
                kind="harbor",
                summary="Sandstone cellars and brick weigh-houses crowding the tidal basin.",
                atmosphere="Tar smoke, gull cries, and wet slate underfoot.",
                architecture="Red sandstone retaining walls and Dutch-gabled brick warehouses.",
                reliability_tier=SourceReliabilityTier.GAZETTEER,
                source_urls=["https://www.openstreetmap.org/way/10102"],
                adaptation_notes="Parallel of Exeter Quay for 1840s gaslamp harbour mystery.",
            ),
            SynthesizedPlace(
                key="bell_close",
                real_world_name="Cathedral Close",
                fictional_name="Bell Close",
                kind="quarter",
                summary="Walled elm square dominated by the twin-towered minster and timber merchant halls.",
                atmosphere="Quiet chimes and iron lanterns behind stone gates.",
                architecture="Twin-towered gothic sandstone church and jettied oak houses.",
                reliability_tier=SourceReliabilityTier.HISTORICAL,
                source_urls=["https://www.openstreetmap.org/way/10101"],
                adaptation_notes="Parallel of Cathedral Close.",
            ),
            SynthesizedPlace(
                key="lowbridge",
                real_world_name="St Thomas",
                fictional_name="Lowbridge",
                kind="suburb",
                summary="Flood-prone tannery ward across the arched bridge where river mist pools.",
                atmosphere="Soot, tallow lamps, and ironmonger hammers.",
                reliability_tier=SourceReliabilityTier.LOCAL_LORE,
                source_urls=["https://www.openstreetmap.org/node/10104"],
                adaptation_notes="Parallel of St Thomas.",
            ),
        ],
        factions=[
            SynthesizedFaction(
                key="canal_wardens",
                real_world_name="Exeter Custom House",
                fictional_name="The Canal Wardens",
                kind="guild",
                summary="Toll collectors and lock-keepers controlling every lighter entering the basin.",
                home_place_key="redwater_quay",
                reliability_tier=SourceReliabilityTier.HISTORICAL,
                source_urls=["https://en.wikipedia.org/wiki/Exeter"],
                adaptation_notes="Adapted from the wool-trade Custom House.",
            )
        ],
        events=[
            SynthesizedEvent(
                key="lock_charter",
                real_world_name="Exeter Ship Canal Opening",
                fictional_name="The Deep-Cut Lock Charter",
                era_label="Three centuries before the story",
                summary="Merchants bypassed the river weir by cutting a locked ship channel to the sea.",
                place_keys=["redwater_quay"],
                reliability_tier=SourceReliabilityTier.HISTORICAL,
                source_urls=["https://en.wikipedia.org/wiki/Exeter"],
            )
        ],
        culture_notes=[
            SynthesizedCultureNote(
                key="leat_mist",
                title="Mill-leat fog bells",
                category="atmosphere",
                content="Watchmen strike bronze handbells along the leats when autumn fog rolls upriver.",
                reliability_tier=SourceReliabilityTier.LOCAL_LORE,
            )
        ],
        visual_cues=VisualCues(
            architecture="Red sandstone wharves, arched stone bridges, twin-towered gothic stone church",
            climate_and_light="Amber gaslamp haze over wet autumn cobblestones",
            palette_and_materials="Iron rust, red sandstone, slate grey, dark river water",
            avoid_cues="modern cars, asphalt roads, neon signs",
            prompt_seeds=[
                "Gaslamp view of Redwater Quay at dusk with red sandstone cellars and river mist."
            ],
        ),
    )


@pytest.mark.asyncio
async def test_world_research_requires_opt_in_and_runs_end_to_end_with_leak_and_privacy_guards(
    auth_client, fake_container, monkeypatch
) -> None:
    ws_id, project_id = _setup_project(auth_client, fake_container)

    # 1. Refuses starting dossier when web research is off for the story
    refused = auth_client.post(
        f"/api/v1/projects/{project_id}/world-research/dossiers",
        json={
            "anchor_query": "Exeter, Devon",
            "parallelism_mode": "fictional_parallel",
            "effort": "quick",
        },
    )
    assert refused.status_code == 503

    # 2. Opt-in research for the story (quick tier works WITHOUT any BYOK search key!)
    toggle = auth_client.put(
        f"/api/v1/projects/{project_id}/research/settings",
        json={"enabled": True},
    )
    assert toggle.status_code == 200, toggle.text

    # Estimate quick vs standard without BYOK key
    est_quick = auth_client.post(
        f"/api/v1/projects/{project_id}/world-research/estimate",
        json={
            "anchor_query": "Exeter, Devon",
            "parallelism_mode": "fictional_parallel",
            "effort": "quick",
        },
    )
    assert est_quick.status_code == 200
    assert est_quick.json()["open_data_calls"] == 3
    assert est_quick.json()["web_search_queries"] == 0

    est_std = auth_client.post(
        f"/api/v1/projects/{project_id}/world-research/estimate",
        json={
            "anchor_query": "Exeter, Devon",
            "parallelism_mode": "fictional_parallel",
            "effort": "standard",
        },
    )
    assert est_std.status_code == 200
    assert est_std.json()["byok_search_active"] is False
    assert any("No web search key" in n for n in est_std.json()["notices"])

    # 3. Start dossier job with manual excerpt (login-walled local group notes)
    fake_container.ai.queue(_exeter_parallel_dossier())
    started = auth_client.post(
        f"/api/v1/projects/{project_id}/world-research/dossiers",
        json={
            "anchor_query": "Exeter, Devon",
            "era_genre_brief": "1840s gaslamp harbour mystery",
            "parallelism_mode": "fictional_parallel",
            "effort": "quick",
            "travel_mode": "walking",
            "manual_excerpts": [
                {
                    "title": "Local heritage Facebook group note",
                    "source_label": "pasted local forum excerpt",
                    "content": "Old locals still call the steep cobbled shortcut behind the quay the Smuggler Steps.",
                }
            ],
            "confirmed_tokens": 20000,
        },
    )
    assert started.status_code == 202, started.text
    dossier_id = started.json()["dossier"]["id"]

    # Run queued background job
    job = await fake_container.job_runner.run_once()
    assert job is not None

    fetched = auth_client.get(f"/api/v1/projects/{project_id}/world-research/dossiers/{dossier_id}")
    assert fetched.status_code == 200
    body = fetched.json()
    assert body["status"] == "draft"
    content = body["content"]
    assert len(content["places"]) >= 3
    assert len(content["distances"]) >= 3
    assert len(content["citations"]) >= 2
    assert len(content["manual_excerpts"]) == 1
    redwater = next(p for p in content["places"] if p["key"] == "redwater_quay")
    assert redwater["osm_id"] == "way/10102"
    assert redwater["norm_x"] is not None and 0.06 <= redwater["norm_x"] <= 0.94
    assert redwater["norm_y"] is not None and 0.06 <= redwater["norm_y"] <= 0.94

    # 4. Curate dossier: rename Lowbridge -> Mistford and add another manual excerpt
    for p in content["places"]:
        if p["key"] == "lowbridge":
            p["fictional_name"] = "Mistford"
    patched = auth_client.patch(
        f"/api/v1/projects/{project_id}/world-research/dossiers/{dossier_id}",
        json={
            "content": content,
            "add_manual_excerpts": [
                {
                    "title": "Dockside rivalry",
                    "source_label": "author notes",
                    "content": "Lightermen from Mistford refuse to drink in Bell Close taverns.",
                }
            ],
        },
    )
    assert patched.status_code == 200
    assert len(patched.json()["content"]["manual_excerpts"]) == 2

    # 5. Seed to review -> MUST emit VIA_WEB proposal and NEVER auto-keep under delegation!
    seeded = auth_client.post(
        f"/api/v1/projects/{project_id}/world-research/dossiers/{dossier_id}/seed-review",
        json={"include_events": True, "include_distances": True},
    )
    assert seeded.status_code == 200, seeded.text
    seed_body = seeded.json()
    assert seed_body["via"] == "web"
    assert seed_body["status"] == "needs_review"
    assert seed_body["operations_count"] >= 5
    assert seed_body["notes_saved"] >= 2
    assert seed_body["mappings_saved"] >= 4
    assert len(seed_body["suggested_travel_times"]) >= 3

    # Verify delegation service explicitly refuses VIA_WEB even if all rules were eligible
    proposal_id = seed_body["proposal_id"]
    from backend.domain.delegation import VIA_WEB
    from backend.domain.identity import AccessScope

    local_scope = AccessScope(
        auth_mode="local", workspace_id=ws_id, project_id=project_id, actor_user_id="usr_local"
    )
    monkeypatch.setattr(fake_container.settings, "AI_MODEL_AGENT", "research-agent")
    estimate = await fake_container.world_research_service.estimate(
        local_scope, ws_id, project_id, anchor_query="Exeter, Devon"
    )
    assert estimate.sending.model == "research-agent"
    considered = await fake_container.delegation_service.consider(
        local_scope, proposal_id, via=VIA_WEB
    )
    assert considered.kept is False

    # Parallel map ledger holds real<->fictional links
    pmap = auth_client.get(f"/api/v1/projects/{project_id}/world-research/parallel-map")
    assert pmap.status_code == 200
    mappings = pmap.json()["items"]
    redwater_map = next(m for m in mappings if m["fictional_name"] == "Redwater Quay")
    assert redwater_map["real_world_name"] == "Exeter Quay"
    redwater_entity_id = redwater_map["canon_entity_id"]

    # 6. Approve and commit the VIA_WEB proposal through the normal review gate
    decided = auth_client.post(
        f"/api/v1/projects/{project_id}/mutations/{proposal_id}/approve",
        json={"note": "Looks cohesive"},
    )
    assert decided.status_code == 200, decided.text
    committed = auth_client.post(f"/api/v1/projects/{project_id}/mutations/{proposal_id}/commit")
    assert committed.status_code == 200, committed.text
    rev = committed.json()["revision"]

    # 7. DRAFTING LEAK GUARD: build ContextService packet for a scene at Redwater Quay
    # and prove "Exeter" / "Exeter Quay" NEVER leak into drafting context!
    char_res = auth_client.post(
        f"/api/v1/projects/{project_id}/entities",
        json={
            "type": "Character",
            "name": "Mara Voss",
            "attributes": {"role": "investigator"},
            "expected_revision": rev,
        },
    )
    assert char_res.status_code == 201, char_res.text
    mara_id = char_res.json()["id"]
    rev += 1

    # Add a canon secret to test outbound drill-down privacy too!
    secret_res = auth_client.post(
        f"/api/v1/projects/{project_id}/facts",
        json={
            "proposition": {
                "subject_id": mara_id,
                "predicate": "HAS_NAME",
                "object": {"kind": "string", "value": "SecretSmugglerQueen"},
            },
            "visibility": "secret",
            "expected_revision": rev,
        },
    )
    assert secret_res.status_code == 201, secret_res.text
    rev += 1

    scene_res = auth_client.post(
        f"/api/v1/projects/{project_id}/plan",
        json={
            "kind": "scene",
            "title": "Fog on the Basin",
            "summary": "Mara inspects the brick weigh-house at Redwater Quay.",
            "refs": [
                {"entity_id": mara_id, "role": "point_of_view"},
                {"entity_id": redwater_entity_id, "role": "place"},
            ],
            "expected_revision": rev,
        },
    )
    assert scene_res.status_code == 201, scene_res.text
    plan_id = scene_res.json()["id"]

    ctx_res = auth_client.get(f"/api/v1/projects/{project_id}/plan/{plan_id}/context")
    assert ctx_res.status_code == 200, ctx_res.text
    ctx_blob = ctx_res.text.lower()
    assert "redwater quay" in ctx_blob
    assert "exeter" not in ctx_blob
    assert "cathedral close" not in ctx_blob

    # 8. OUTBOUND PRIVACY GUARD: drill down on Redwater Quay with a prompt mentioning Mara Voss & secret
    fake_container.world_open_data.calls.clear()
    fake_container.ai.queue(_exeter_parallel_dossier())
    drill = auth_client.post(
        f"/api/v1/projects/{project_id}/world-research/dossiers",
        json={
            "anchor_query": "",
            "drill_down_entity_id": redwater_entity_id,
            "focus": "1840s customs cellars for @MaraVoss and SecretSmugglerQueen at Redwater Quay",
            "parallelism_mode": "fictional_parallel",
            "effort": "quick",
            "confirmed_tokens": 20000,
        },
    )
    assert drill.status_code == 202, drill.text
    drill_anchor = drill.json()["dossier"]["anchor_query"]
    assert drill_anchor.startswith("Exeter Quay")
    assert "Redwater" not in drill_anchor
    assert "Mara" not in drill_anchor
    assert "SecretSmugglerQueen" not in drill_anchor

    await fake_container.job_runner.run_once()
    for _method, arg in fake_container.world_open_data.calls:
        assert "Redwater" not in arg
        assert "Mara" not in arg
        assert "SecretSmugglerQueen" not in arg

    # 9. SEED VISUALS: updates VisualStyle negative_guidance without leaking "Exeter"
    vis = auth_client.post(
        f"/api/v1/projects/{project_id}/world-research/dossiers/{dossier_id}/seed-visuals",
        json={"theme_id": "painterly"},
    )
    assert vis.status_code == 200, vis.text
    vis_body = vis.json()
    assert vis_body["theme_id"] == "painterly"
    assert "modern cars" in vis_body["negative_guidance"]
    assert vis_body["prompt_seeds"]
    assert all("exeter" not in seed.lower() for seed in vis_body["prompt_seeds"])

    # 10. ANACHRONISM CHECK endpoint
    fake_container.ai.queue(
        AnachronismCheckReport(
            summary="Found one historical anachronism.",
            issues=[
                AnachronismIssue(
                    severity="warn",
                    category="anachronism",
                    quote="petrol lorry",
                    explanation="Petrol lorries did not exist in the 1840s.",
                    dossier_reference="Era brief: 1840s gaslamp harbour mystery",
                )
            ],
        )
    )
    anach = auth_client.post(
        f"/api/v1/projects/{project_id}/world-research/dossiers/{dossier_id}/check-anachronisms",
        json={"text": "A petrol lorry rattled past the red sandstone weigh-house."},
    )
    assert anach.status_code == 200, anach.text
    assert len(anach.json()["issues"]) == 1
    assert anach.json()["issues"][0]["category"] == "anachronism"

    # A direct ID must respect the same branch as the listing, including all write paths.
    base = f"/api/v1/projects/{project_id}"
    alt = auth_client.post(f"{base}/what-ifs", json={"name": "A different port"}).json()["id"]
    headers = {"X-Story-Branch": alt}
    item = f"{base}/world-research/dossiers/{dossier_id}"
    assert auth_client.get(item, headers=headers).status_code == 404
    assert (
        auth_client.patch(item, headers=headers, json={"era_genre_brief": "Other"}).status_code
        == 404
    )
    for action in ("seed-review", "seed-visuals", "check-anachronisms"):
        body = {"text": "The quay."} if action == "check-anachronisms" else {}
        assert auth_client.post(f"{item}/{action}", headers=headers, json=body).status_code == 404
    assert auth_client.delete(item, headers=headers).status_code == 404
    assert auth_client.get(item).status_code == 200

    # 11. ARCHIVE FORMAT V6 ROUND-TRIP: dossiers & parallel mappings survive export -> restore!
    exported = await fake_container.archive_service.export_project(ws_id, project_id)
    assert exported["format_version"] == "6"
    assert len(exported.get("world_research_dossiers") or []) == 2
    assert len(exported.get("world_parallel_mappings") or []) >= 4

    proj2 = "restored-devon"
    restored = await fake_container.archive_service.import_project(ws_id, proj2, exported)
    assert restored.get("world_research_dossiers") == 2
    assert (restored.get("world_parallel_mappings") or 0) >= 4

    restored_dossiers = await fake_container.world_research_store.list_dossiers(
        ws_id, proj2, all_branches=True
    )
    restored_map = await fake_container.world_research_store.list_mappings(
        ws_id, proj2, all_branches=True
    )
    assert len(restored_dossiers) == 2
    assert any(m.real_world_name == "Exeter Quay" for m in restored_map)


def test_retrying_world_research_reuses_its_dossier_and_checks_the_anchor(
    auth_client, fake_container
):
    _, project_id = _setup_project(auth_client, fake_container)
    base = f"/api/v1/projects/{project_id}"
    auth_client.put(f"{base}/research/settings", json={"enabled": True})
    url = f"{base}/world-research/dossiers"
    headers = {"Idempotency-Key": "research-request"}
    body = {"anchor_query": "Exeter, Devon", "effort": "quick", "confirmed_tokens": 20000}
    first = auth_client.post(url, json=body, headers=headers)
    assert first.status_code == 202, first.text
    assert auth_client.post(url, json=body, headers=headers).json() == first.json()
    assert (
        auth_client.post(url, json={**body, "anchor_query": "Bristol"}, headers=headers).status_code
        == 409
    )
    assert len(auth_client.get(url).json()["items"]) == 1
