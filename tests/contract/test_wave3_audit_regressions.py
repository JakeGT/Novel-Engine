"""Regression tests for Wave 3A–3D & Archive v6 audit hardening (PR #13)."""

from __future__ import annotations

import math
import time

import httpx
import pytest
from pydantic import ValidationError as PydanticValidationError

from backend.adapters.research import HttpResearchAdapter
from backend.adapters.world_open_data import LandmarkResult
from backend.domain.beta_reader import BetaLens, BetaSceneInput, beta_reader_scene_messages
from backend.domain.character_voice import CharacterVoiceProfile, SpeechRules, resolve_voice_profile
from backend.domain.manuscript import (
    CompiledChapter,
    CompiledManuscript,
    CompiledScene,
    FrontMatter,
    export_docx,
    export_epub,
    export_latex,
)
from backend.domain.world_research import (
    DossierCitation,
    DossierPlace,
    DossierStatus,
    ParallelismMode,
    ResearchEffort,
    SourceReliabilityTier,
    SynthesizedPlace,
    SynthesizedWorldDossier,
    WorldDossierContent,
    WorldResearchDossier,
    build_drilldown_query,
    world_research_anachronism_messages,
    world_research_dossier_messages,
)
from backend.domain.world_research_assembly import assemble_dossier_content
from backend.services.archive_v5 import validate_v5_sections
from tests.contract.test_mcp import _project, _sample_story

pytestmark = pytest.mark.contract


def test_beat_sheet_duplicate_ids_complete_instantly_without_cpu_freeze(
    auth_client, fake_container
) -> None:
    """20 duplicate beat IDs must deduplicate via random UUID tail in milliseconds (not 65s/dup)."""
    _sample_story(auth_client, fake_container)
    base = f"/api/v1/projects/{_project(fake_container)}"
    scene = auth_client.post(
        f"{base}/plan", json={"kind": "scene", "title": "Rapid Beats", "expected_revision": 1}
    ).json()

    started = time.monotonic()
    resp = auth_client.put(
        f"{base}/plan/{scene['id']}/studio/beat-sheet",
        json={
            "opening_bridge": "Storm breaks.",
            "beats": [{"id": "dup", "text": f"Beat {i}"} for i in range(20)],
        },
    )
    elapsed = time.monotonic() - started
    assert resp.status_code == 200, resp.text
    assert elapsed < 2.0, f"Duplicate beat ID deduplication stalled for {elapsed:.2f}s"
    beat_ids = [b["id"] for b in resp.json()["beats"]]
    assert len(beat_ids) == 20 and len(set(beat_ids)) == 20


def test_character_voice_what_if_copy_on_write_cross_entity_rejection_and_nan_validation(
    auth_client, fake_container
) -> None:
    """What-If edits must not erase Main voices, cross-entity profile_id returns 404, NaN returns 422."""
    names = _sample_story(auth_client, fake_container)
    base = f"/api/v1/projects/{_project(fake_container)}"
    ines = names["Ines Varga"]
    rooke = names["Captain Rooke"]

    # 1. Save voice on Main
    main_saved = auth_client.put(
        f"{base}/entities/{ines}/voice",
        json={"speech_rules": {"cadence": "Main cadence"}},
    )
    assert main_saved.status_code == 200, main_saved.text
    main_profile_id = main_saved.json()["id"]

    # 2. Cross-entity profile_id must be rejected with 404 (never overwrite Ines!)
    cross = auth_client.put(
        f"{base}/entities/{rooke}/voice",
        json={"profile_id": main_profile_id, "speech_rules": {"cadence": "Hijacked"}},
    )
    assert cross.status_code == 404

    # 3. Create a What-If branch and edit the inherited Main profile on the What-If
    wi = auth_client.post(f"{base}/what-ifs", json={"name": "Branch Voice Test"}).json()
    branch_id = wi["id"]
    branch_saved = auth_client.put(
        f"{base}/entities/{ines}/voice",
        headers={"X-Story-Branch": branch_id},
        json={"profile_id": main_profile_id, "speech_rules": {"cadence": "What-If cadence"}},
    )
    assert branch_saved.status_code == 200, branch_saved.text
    assert branch_saved.json()["id"] != main_profile_id

    # Main voice is completely preserved!
    main_after = auth_client.get(f"{base}/entities/{ines}/voice").json()
    assert main_after["active_profile"]["id"] == main_profile_id
    assert main_after["active_profile"]["speech_rules"]["cadence"] == "Main cadence"

    # 4. NaN / Infinity applies_from rejected with 422
    bad_nan = auth_client.put(
        f"{base}/entities/{ines}/voice",
        content='{"speech_rules": {"cadence": "ok"}, "applies_from": NaN}',
        headers={"Content-Type": "application/json"},
    )
    assert bad_nan.status_code in (400, 422)

    # 5. Untimed default voice ranks above late-book timed voice when scene_moment is None
    default_profile = CharacterVoiceProfile(
        id="cvp_default",
        workspace_id="w",
        project_id="p",
        entity_id=ines,
        speech_rules=SpeechRules(cadence="early default"),
        applies_from=None,
        applies_until=None,
    )
    late_profile = CharacterVoiceProfile(
        id="cvp_late",
        workspace_id="w",
        project_id="p",
        entity_id=ines,
        speech_rules=SpeechRules(cadence="post-twist cold"),
        applies_from=90.0,
        applies_until=None,
    )
    resolved = resolve_voice_profile([late_profile, default_profile], scene_moment=None)
    assert resolved is not None and resolved.id == "cvp_default"


def test_beta_reader_strips_tk_markers_and_idempotency_avoids_orphan_runs(
    auth_client, fake_container
) -> None:
    """[TK] notes must never reach the spoiler-free reader prompt; Idempotency-Key avoids duplicate runs."""
    scene_in = BetaSceneInput.from_raw_prose(
        scene_number=1,
        scene_title="Opening",
        raw_prose="Mara hid the ring [TK: reveal later that Rooke is her brother].",
    )
    msgs = beta_reader_scene_messages(scene_input=scene_in, lens=BetaLens.SKEPTIC)
    user_body = msgs[-1]["content"]
    assert "Rooke is her brother" not in user_body
    assert "Mara hid the ring" in user_body

    _sample_story(auth_client, fake_container)
    base = f"/api/v1/projects/{_project(fake_container)}"
    scene = auth_client.post(
        f"{base}/plan", json={"kind": "scene", "title": "S1", "expected_revision": 1}
    ).json()
    auth_client.put(
        f"{base}/plan/{scene['id']}/studio/text",
        json={"content": "Fog drifted over the pilings."},
    )

    first = auth_client.post(
        f"{base}/beta-reader/runs",
        headers={"Idempotency-Key": "beta-idem-1"},
        json={"scope_kind": "whole", "lens": "general"},
    )
    assert first.status_code == 202, first.text
    second = auth_client.post(
        f"{base}/beta-reader/runs",
        headers={"Idempotency-Key": "beta-idem-1"},
        json={"scope_kind": "whole", "lens": "general"},
    )
    assert second.status_code == 202, second.text
    assert second.json()["run"]["id"] == first.json()["run"]["id"]
    listed = auth_client.get(f"{base}/beta-reader/runs").json()["items"]
    assert len(listed) == 1


def test_manuscript_export_sanitizes_xml_control_chars_and_latex_memoir() -> None:
    """DOCX/EPUB must survive XML 1.0 control chars; LaTeX escapes ellipsis and avoids geometry+memoir."""
    scene = CompiledScene(
        plan_id="sc_1",
        scene_number=1,
        title="Pier\x00One",
        arc_id=None,
        arc_title=None,
        beat_id=None,
        beat_title=None,
        pov_name=None,
        source_id="src_1",
        version_id="ver_1",
        plain_prose="Wait\u2026 she whispered\x0b softly.\x07",
        paragraphs=("Wait\u2026 she whispered\x0b softly.\x07",),
        words=4,
    )
    manuscript = CompiledManuscript(
        front_matter=FrontMatter(
            title="Harbor\x0cTale\nLine2",
            subtitle="Sub\x01title",
            author_name="J.\u00a0Author",
        ),
        branch_id=None,
        grouping="beats_as_chapters",
        scene_break="* * *",
        chapters=(
            CompiledChapter(number=1, title="Ch\x08One", part_title=None, scenes=(scene,), words=4),
        ),
        total_scenes=1,
        written_scenes=1,
        total_words=4,
        tk_count=0,
    )

    docx_bytes = export_docx(manuscript)
    assert docx_bytes[:2] == b"PK"

    epub_bytes = export_epub(manuscript)
    assert epub_bytes[:2] == b"PK"

    tex = export_latex(manuscript, document_class="memoir").decode("utf-8")
    assert r"\documentclass[11pt,openany]{memoir}" in tex
    assert r"\usepackage[" not in tex or "geometry" not in tex
    assert r"\ldots{}" in tex
    assert "\x00" not in tex and "\x07" not in tex


def test_world_research_fence_url_xss_privacy_and_idempotent_seeding(
    auth_client, fake_container
) -> None:
    """Verify fence() preserves source text, javascript: URLs rejected, parallel name leaks blocked, and seeding is idempotent."""
    # 1. fence() regression check in world_research & research adapter
    dossier_msgs = world_research_dossier_messages(
        anchor_query="Exeter, Devon",
        era_genre_brief="1840s gaslamp",
        parallelism_mode=ParallelismMode.FICTIONAL_PARALLEL,
        effort=ResearchEffort.QUICK,
        open_data_json="UNIQUE_OPEN_DATA_FACT_777",
        web_excerpts=["UNIQUE_WEB_EVIDENCE_888"],
        manual_excerpts=["UNIQUE_MANUAL_EXCERPT_999"],
        existing_mappings_summary="UNIQUE_EXISTING_MAP_111",
    )
    combined = "\n".join(m["content"] for m in dossier_msgs)
    for marker in (
        "UNIQUE_OPEN_DATA_FACT_777",
        "UNIQUE_WEB_EVIDENCE_888",
        "UNIQUE_MANUAL_EXCERPT_999",
        "UNIQUE_EXISTING_MAP_111",
    ):
        assert marker in combined

    anach_msgs = world_research_anachronism_messages(
        anchor_query="Exeter, Devon",
        era_genre_brief="1840s",
        dossier_facts="UNIQUE_DOSSIER_FACT_555",
        scene_text="UNIQUE_SCENE_PROSE_666",
    )
    anach_text = "\n".join(m["content"] for m in anach_msgs)
    assert "UNIQUE_DOSSIER_FACT_555" in anach_text
    assert "UNIQUE_SCENE_PROSE_666" in anach_text

    import asyncio

    fetcher = HttpResearchAdapter(
        allow_private=True,
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                headers={"content-type": "text/plain"},
                text="UNIQUE_RESEARCH_BODY_444",
            )
        ),
    )
    fetched = asyncio.run(fetcher.fetch_page("https://example.org/page"))
    assert "UNIQUE_RESEARCH_BODY_444" in fetched.fenced_excerpt
    assert "<<<" in fetched.fenced_excerpt and "END" in fetched.fenced_excerpt

    # 2. Unsafe javascript: URL rejected by DossierCitation
    with pytest.raises(PydanticValidationError):
        DossierCitation(url="javascript:alert(1)", title="XSS")

    # 3. Drill-down query strips single-token proper names without corrupting normal words
    cleaned = build_drilldown_query(
        real_world_name="Exeter Quay",
        focus="architecture near Mara and Voss",
        forbidden_terms=["Mara Voss", "Redwater"],
    )
    assert "architecture" in cleaned
    assert "Mara" not in cleaned and "Voss" not in cleaned

    # 4. Backfilled OSM landmarks in fictional_parallel are unselected and carry no real-name leak
    stub_dossier = WorldResearchDossier(
        id="wrd_test",
        workspace_id="w",
        project_id="p",
        branch_id=None,
        anchor_query="Exeter, Devon",
        era_genre_brief="1840s gaslamp",
        parallelism_mode=ParallelismMode.FICTIONAL_PARALLEL,
        effort=ResearchEffort.QUICK,
        status=DossierStatus.DRAFT,
    )
    assembled = assemble_dossier_content(
        dossier=stub_dossier,
        primary_geo=None,
        wiki=None,
        landmarks=[LandmarkResult(name="Rougemont Castle", kind="castle", lat=50.726, lon=-3.531)],
        synthesized=SynthesizedWorldDossier(
            summary="Port city.",
            places=[
                SynthesizedPlace(
                    key="quay",
                    real_world_name="Exeter Quay",
                    fictional_name="Tidestone Quay",
                    kind="harbor",
                    summary="Red sandstone wharves.",
                    reliability_tier=SourceReliabilityTier.GAZETTEER,
                )
            ],
        ),
        citations=[],
        notices=[],
        travel_mode="walking",
        story_unit="hour",
    )
    backfilled = [p for p in assembled.places if p.real_world_name == "Rougemont Castle"]
    assert len(backfilled) == 1
    assert backfilled[0].selected is False
    assert "Rougemont" not in backfilled[0].fictional_name

    # 5. seed_to_review rejects selected fictional name that leaks real-world name & is idempotent when clean
    _sample_story(auth_client, fake_container)
    base = f"/api/v1/projects/{_project(fake_container)}"
    assert auth_client.put(f"{base}/research/settings", json={"enabled": True}).status_code == 200

    fake_container.ai.queue(
        SynthesizedWorldDossier(
            summary="River port.",
            places=[
                SynthesizedPlace(
                    key="quay",
                    real_world_name="Exeter Quay",
                    fictional_name="Tidestone Quay",
                    kind="harbor",
                    summary="Sandstone basin.",
                    reliability_tier=SourceReliabilityTier.GAZETTEER,
                )
            ],
        )
    )
    started = auth_client.post(
        f"{base}/world-research/dossiers",
        headers={"Idempotency-Key": "wrd-idem-1"},
        json={
            "anchor_query": "Exeter, Devon",
            "parallelism_mode": "fictional_parallel",
            "effort": "quick",
        },
    )
    assert started.status_code == 202, started.text
    dossier_id = started.json()["dossier"]["id"]

    # Retry with same Idempotency-Key returns same dossier without duplicating
    retry = auth_client.post(
        f"{base}/world-research/dossiers",
        headers={"Idempotency-Key": "wrd-idem-1"},
        json={
            "anchor_query": "Exeter, Devon",
            "parallelism_mode": "fictional_parallel",
            "effort": "quick",
        },
    )
    assert retry.status_code == 202
    assert retry.json()["dossier"]["id"] == dossier_id

    # Patching while queued is refused (400 ValidationError)
    blocked_patch = auth_client.patch(
        f"{base}/world-research/dossiers/{dossier_id}",
        json={"content": {"summary": "Injected"}},
    )
    assert blocked_patch.status_code == 400

    # Run job to draft
    import asyncio

    asyncio.run(fake_container.job_runner.run_once())

    # Inject a real-name leak into fictional_name and verify seed-review refuses with 400
    loaded = auth_client.get(f"{base}/world-research/dossiers/{dossier_id}").json()
    leaked_content = dict(loaded["content"])
    leaked_places = [dict(p) for p in leaked_content["places"]]
    leaked_places[0]["fictional_name"] = "Exeter Quay Parallel"
    leaked_places[0]["selected"] = True
    leaked_content["places"] = leaked_places
    assert (
        auth_client.patch(
            f"{base}/world-research/dossiers/{dossier_id}",
            json={"content": leaked_content},
        ).status_code
        == 200
    )
    leaked_seed = auth_client.post(
        f"{base}/world-research/dossiers/{dossier_id}/seed-review", json={}
    )
    assert leaked_seed.status_code == 400

    # Fix the fictional name and seed twice -> idempotent notes & mappings count
    leaked_places[0]["fictional_name"] = "Tidestone Quay"
    assert (
        auth_client.patch(
            f"{base}/world-research/dossiers/{dossier_id}",
            json={"content": leaked_content},
        ).status_code
        == 200
    )
    first_seed = auth_client.post(
        f"{base}/world-research/dossiers/{dossier_id}/seed-review", json={}
    )
    assert first_seed.status_code == 200, first_seed.text
    second_seed = auth_client.post(
        f"{base}/world-research/dossiers/{dossier_id}/seed-review", json={}
    )
    assert second_seed.status_code == 200, second_seed.text
    assert second_seed.json()["notes_saved"] == 0


def test_archive_v6_validation_rejects_malformed_sections_and_over_limit_entries() -> None:
    """validate_v5_sections must enforce entry caps, enums, and WorldDossierContent structure."""
    # Invalid dossier status
    err1 = validate_v5_sections(
        {
            "world_research_dossiers": [
                {
                    "id": "wrd_1",
                    "anchor_query": "Exeter",
                    "parallelism_mode": "fictional_parallel",
                    "effort": "quick",
                    "status": "bogus_status",
                    "content": {},
                }
            ]
        },
        {},
    )
    assert err1 is not None and "invalid enum" in err1

    # Invalid coordinates on parallel mapping
    err2 = validate_v5_sections(
        {
            "world_parallel_mappings": [
                {
                    "id": "wpm_1",
                    "dossier_id": "wrd_1",
                    "canon_entity_id": "ent_1",
                    "real_world_name": "Exeter",
                    "fictional_name": "Tidestone",
                    "lat": math.nan,
                    "lon": -3.5,
                }
            ]
        },
        {},
    )
    assert err2 is not None and "out-of-range coordinates" in err2

    # Entry count cap enforced
    err3 = validate_v5_sections(
        {"research_notes": [{"id": f"rn_{i}", "query": "q", "title": "t"} for i in range(6)]},
        {},
        max_entries=5,
    )
    assert err3 is not None and "research_notes exceeds maximum entry count" in err3

    # Unknown branch reference rejected when not in archive what_ifs
    err4 = validate_v5_sections(
        {
            "what_ifs": [{"id": "br_known", "name": "Known"}],
            "world_research_dossiers": [
                {
                    "id": "wrd_1",
                    "branch": "br_unknown",
                    "anchor_query": "Exeter",
                    "parallelism_mode": "real_world",
                    "effort": "quick",
                    "status": "draft",
                    "content": WorldDossierContent(
                        places=[
                            DossierPlace(
                                key="p1",
                                real_world_name="Exeter",
                                fictional_name="Exeter",
                            )
                        ]
                    ).model_dump(mode="json"),
                }
            ],
        },
        {},
    )
    assert err4 is not None and "unknown branch" in err4
