"""HTTP contract tests for Wave 3B: Revision Inbox, Book Pacing, and Spoiler-Free Beta Reader (ADR-031)."""

from __future__ import annotations

import pytest

from backend.domain.beta_reader import (
    BetaSceneReaction,
    BetaTakeawayReport,
    ReaderMentalModel,
    TakeawayItem,
)
from backend.services.pacing_service import PlanDriftFinding, PlanDriftResult
from tests.contract.test_canon_entities import _project_id, _publish_schema

pytestmark = pytest.mark.contract


def _seed_two_scenes(auth_client, fake_container):
    project_id = _project_id(fake_container)
    _publish_schema(auth_client, project_id)
    base = f"/api/v1/projects/{project_id}"

    mara = auth_client.post(
        f"{base}/entities",
        json={"type": "Character", "name": "Mara Voss", "expected_revision": 0},
    ).json()
    tobin = auth_client.post(
        f"{base}/entities",
        json={"type": "Character", "name": "Tobin Hale", "expected_revision": 1},
    ).json()

    # Secret fact that MUST NEVER leak into any beta-reader-scene/1 prompt!
    secret_res = auth_client.post(
        f"{base}/facts",
        json={
            "proposition": {
                "subject_id": tobin["id"],
                "predicate": "HAS_NAME",
                "object": {"kind": "string", "value": "SECRET_CRIMSON_SYNDICATE_MOLE"},
            },
            "visibility": "secret",
            "expected_revision": 2,
        },
    )
    assert secret_res.status_code == 201, secret_res.text
    secret_fact = secret_res.json()

    # Fact meant to be revealed in Scene 1.
    reveal_res = auth_client.post(
        f"{base}/facts",
        json={
            "proposition": {
                "subject_id": mara["id"],
                "predicate": "HAS_NAME",
                "object": {"kind": "string", "value": "harbor_ledger_keeper"},
            },
            "visibility": "secret",
            "expected_revision": 3,
        },
    )
    assert reveal_res.status_code == 201, reveal_res.text
    reveal_fact = reveal_res.json()

    act1_res = auth_client.post(
        f"{base}/plan",
        json={"kind": "arc", "title": "Act I: Harbor Fog", "expected_revision": 4},
    )
    assert act1_res.status_code == 201, act1_res.text
    act1 = act1_res.json()

    scene1_res = auth_client.post(
        f"{base}/plan",
        json={
            "kind": "scene",
            "parent_id": act1["id"],
            "title": "Scene One: Lantern Quay",
            "summary": "PLAN_ONLY_SECRET_SUMMARY_DO_NOT_LEAK_S1",
            "refs": [{"entity_id": mara["id"], "role": "point_of_view"}],
            "intent": {
                "goal": "Hide the harbor ledger",
                "obstacle": "Tobin's patrol",
                "outcome": "yes_but",
            },
            "expected_revision": 5,
        },
    )
    assert scene1_res.status_code == 201, scene1_res.text
    scene1 = scene1_res.json()

    rev_res = auth_client.put(
        f"{base}/plan/{scene1['id']}/reveals",
        json={
            "reveals": [{"fact_id": reveal_fact["id"], "how": "shown", "main_reveal": True}],
            "expected_revision": 6,
        },
    )
    assert rev_res.status_code == 200, rev_res.text

    scene2_res = auth_client.post(
        f"{base}/plan",
        json={
            "kind": "scene",
            "parent_id": act1["id"],
            "title": "Scene Two: Salt Cellar",
            "summary": "PLAN_ONLY_SECRET_SUMMARY_DO_NOT_LEAK_S2",
            "refs": [{"entity_id": tobin["id"], "role": "point_of_view"}],
            "intent": {
                "goal": "Intercept the courier",
                "obstacle": "Locked cellar gate",
                "outcome": "no_and",
            },
            "expected_revision": 7,
        },
    )
    assert scene2_res.status_code == 201, scene2_res.text
    scene2 = scene2_res.json()

    s1_prose = (
        '@"Mara Voss" tucked the soaked parcel under her oilskin coat [TK: verify brass lock]. '
        '"Wait by the south pier," she muttered.'
    )
    s2_prose = (
        '@"Tobin Hale" rattled the iron latch of the salt cellar and found a UNIQUE_SCENE_TWO_CLUE '
        "scratched into the limestone."
    )
    assert (
        auth_client.put(
            f"{base}/plan/{scene1['id']}/studio/text", json={"content": s1_prose}
        ).status_code
        == 200
    )
    assert (
        auth_client.put(
            f"{base}/plan/{scene2['id']}/studio/text", json={"content": s2_prose}
        ).status_code
        == 200
    )
    return {
        "project_id": project_id,
        "base": base,
        "mara": mara,
        "tobin": tobin,
        "act1": act1,
        "scene1": scene1,
        "scene2": scene2,
        "secret_fact": secret_fact,
        "reveal_fact": reveal_fact,
    }


@pytest.mark.asyncio
async def test_revision_inbox_ripples_tk_and_archive_roundtrip(auth_client, fake_container) -> None:
    w = _seed_two_scenes(auth_client, fake_container)
    base = w["base"]

    # Create a Ripple Note targeting Scene 1, dropped while writing Scene 2
    ripple_res = auth_client.post(
        f"{base}/comments",
        json={
            "target_kind": "scene",
            "target_id": w["scene1"]["id"],
            "body": "Plant the brass cellar key earlier so Scene 2 pays off.",
            "comment_kind": "ripple",
            "origin_target_kind": "scene",
            "origin_target_id": w["scene2"]["id"],
        },
    )
    assert ripple_res.status_code == 201, ripple_res.text
    ripple = ripple_res.json()
    assert ripple["comment_kind"] == "ripple"
    assert ripple["origin_target_id"] == w["scene2"]["id"]

    # Create a regular comment on Scene 2
    note_res = auth_client.post(
        f"{base}/comments",
        json={
            "target_kind": "scene",
            "target_id": w["scene2"]["id"],
            "body": "Tighten the opening verb here.",
        },
    )
    assert note_res.status_code == 201, note_res.text

    inbox = auth_client.get(f"{base}/revision-inbox").json()
    assert inbox["tk_count"] == 1
    assert inbox["open_ripple_count"] == 1
    assert inbox["open_comment_count"] == 1
    assert inbox["tk_markers"][0]["note"] == "verify brass lock"
    assert inbox["tk_markers"][0]["plan_id"] == w["scene1"]["id"]
    assert inbox["ripple_notes"][0]["origin_label"] == "Scene Two: Salt Cellar"
    assert inbox["ripple_notes"][0]["target_label"] == "Scene One: Lantern Quay"

    # Filtering by kind
    only_tk = auth_client.get(f"{base}/revision-inbox", params={"kind": "tk"}).json()
    assert len(only_tk["tk_markers"]) == 1
    assert only_tk["ripple_notes"] == []
    assert only_tk["comments"] == []

    # Resolving moves the ripple out of open view
    assert auth_client.post(f"{base}/comments/{ripple['id']}/resolve").status_code == 200
    after = auth_client.get(f"{base}/revision-inbox").json()
    assert after["open_ripple_count"] == 0
    assert after["resolved_count"] == 1

    # Archive v6 round-trip preserves comment_kind and origin_target_id
    exported = auth_client.post(f"{base}/archive/export").json()
    assert exported["format_version"] == "6"
    ws = exported["project"]["workspace_id"]
    await fake_container.archive_service.import_project(ws, "restored_ripples", exported)
    restored = await fake_container.comment_store.get_comment(ws, "restored_ripples", ripple["id"])
    assert restored is not None
    assert restored.comment_kind.value == "ripple"
    assert restored.origin_target_id == w["scene2"]["id"]


def test_book_pacing_and_opt_in_plan_drift_check(auth_client, fake_container, monkeypatch) -> None:
    w = _seed_two_scenes(auth_client, fake_container)
    base = w["base"]

    pacing_res = auth_client.get(f"{base}/pacing")
    assert pacing_res.status_code == 200, pacing_res.text
    pacing = pacing_res.json()
    assert pacing["total_scenes"] == 2
    assert pacing["written_scenes"] == 2
    assert pacing["total_tk_markers"] == 1
    assert len(pacing["arcs"]) == 1
    assert pacing["scenes"][0]["pov_name"] == "Mara Voss"
    assert pacing["scenes"][0]["outcome"] == "yes_but"
    assert pacing["scenes"][0]["planned_summary"] == "PLAN_ONLY_SECRET_SUMMARY_DO_NOT_LEAK_S1"
    assert pacing["scenes"][1]["outcome"] == "no_and"

    monkeypatch.setattr(fake_container.settings, "AI_MODEL_CHECK", "role-checker")
    est = auth_client.post(f"{base}/pacing/plan-drift/estimate", json={})
    assert est.status_code == 200, est.text
    assert est.json()["sending"]["model"] == "role-checker"
    assert est.json()["scenes_included"] == 2

    fake_container.ai.queue(
        PlanDriftResult(
            summary="Scene 1 diverges slightly from the planned summary.",
            findings=[
                PlanDriftFinding(
                    scene_number=1,
                    scene_title="Scene One: Lantern Quay",
                    plan_id=w["scene1"]["id"],
                    kind="summary_diverged",
                    severity="warn",
                    message="Mara hides a parcel rather than explicitly naming the ledger.",
                    suggestion="Clarify the ledger in prose or update the plan card.",
                )
            ],
        )
    )
    drift = auth_client.post(f"{base}/pacing/plan-drift", json={})
    assert drift.status_code == 200, drift.text
    body = drift.json()
    assert body["scenes_checked"] == 2
    assert body["prompt_version"] == "check-plan-drift/1"
    assert len(body["findings"]) == 1
    assert body["findings"][0]["kind"] == "summary_diverged"


@pytest.mark.asyncio
async def test_simulated_beta_reader_is_architecturally_spoiler_free(
    auth_client, fake_container, monkeypatch
) -> None:
    w = _seed_two_scenes(auth_client, fake_container)
    base = w["base"]

    monkeypatch.setattr(fake_container.settings, "AI_MODEL_CHECK", "role-checker")
    est = auth_client.post(
        f"{base}/beta-reader/estimate",
        json={"scope_kind": "whole", "lens": "skeptic"},
    )
    assert est.status_code == 200, est.text
    assert est.json()["sending"]["model"] == "role-checker"
    assert est.json()["written_scenes"] == 2

    # Queue Scene 1 reaction, Scene 2 reaction, and post-run Takeaway report.
    fake_container.ai.queue(
        BetaSceneReaction(
            summary_reaction="Atmospheric harbor opening; Mara clearly hides something.",
            emotional_arc="Cautious intrigue",
            questions_raised=["What is inside the soaked parcel?"],
            predictions=["Someone will intercept her at the south pier."],
            confusion_points=[],
            highlights=["Oilskin coat imagery"],
            engagement_score=4,
            updated_mental_model=ReaderMentalModel(
                known_characters=["Mara Voss"],
                believed_facts=["Mara hid a soaked parcel under her coat."],
                open_questions=["What is inside the soaked parcel?"],
                suspected_twists=[],
                emotional_state="Intrigued",
            ),
        )
    )
    fake_container.ai.queue(
        BetaSceneReaction(
            summary_reaction="Tobin discovers a strange clue in the salt cellar.",
            emotional_arc="Rising tension",
            questions_raised=["Who scratched the clue into the limestone?"],
            predictions=["Tobin is chasing Mara."],
            confusion_points=["Unclear how Tobin knew about the cellar."],
            highlights=["Limestone clue"],
            engagement_score=5,
            updated_mental_model=ReaderMentalModel(
                known_characters=["Mara Voss", "Tobin Hale"],
                believed_facts=[
                    "Mara hid a soaked parcel under her coat.",
                    "Tobin found a clue in the salt cellar.",
                ],
                open_questions=["Who scratched the clue?"],
                suspected_twists=[],
                emotional_state="Hooked",
            ),
        )
    )
    fake_container.ai.queue(
        BetaTakeawayReport(
            missed_reveals=[
                TakeawayItem(
                    fact_or_reveal="Mara holds the harbor ledger",
                    scene_number=1,
                    explanation="The prose only called it a 'soaked parcel'; the reader never learned it was the ledger.",
                )
            ],
            telegraphed_twists=[],
            landed_reveals=[],
            unintended_confusions=["Unclear how Tobin knew about the cellar."],
            overall_verdict="Strong suspense, though Scene 1's main reveal did not land explicitly.",
        )
    )

    started = auth_client.post(
        f"{base}/beta-reader/runs",
        json={"scope_kind": "whole", "lens": "skeptic"},
    )
    assert started.status_code == 202, started.text
    run_id = started.json()["run"]["id"]

    # Drive the background job worker to completion.
    processed = await fake_container.job_runner.run_once()
    assert processed is not None and processed.status.value == "succeeded"

    # CRITICAL SPOILER-BLINDNESS ASSERTIONS across captured AI prompts:
    assert len(fake_container.ai.calls) == 3
    scene1_prompt = "\n".join(m["content"] for m in fake_container.ai.calls[0]["messages"])
    scene2_prompt = "\n".join(m["content"] for m in fake_container.ai.calls[1]["messages"])
    takeaway_prompt = "\n".join(m["content"] for m in fake_container.ai.calls[2]["messages"])

    # 1. Secret canon facts NEVER appear in scene-reading prompts.
    assert "SECRET_CRIMSON_SYNDICATE_MOLE" not in scene1_prompt
    assert "SECRET_CRIMSON_SYNDICATE_MOLE" not in scene2_prompt
    # 2. Plan summaries and author-only metadata NEVER appear in scene-reading prompts.
    assert "PLAN_ONLY_SECRET_SUMMARY_DO_NOT_LEAK_S1" not in scene1_prompt
    assert "PLAN_ONLY_SECRET_SUMMARY_DO_NOT_LEAK_S2" not in scene2_prompt
    # 3. Future scene prose NEVER leaks into earlier scene prompts.
    assert "UNIQUE_SCENE_TWO_CLUE" not in scene1_prompt
    assert "UNIQUE_SCENE_TWO_CLUE" in scene2_prompt
    # 4. Raw @ mentions were stripped before reaching the beta reader.
    assert '@"Mara Voss"' not in scene1_prompt
    assert "Mara Voss" in scene1_prompt
    # 5. Scene 2 receives ONLY Scene 1's rolling mental model.
    assert "Mara hid a soaked parcel under her coat." in scene2_prompt
    # 6. Post-run takeaway DOES receive intended reveals and unrevealed secrets for comparison.
    assert "SECRET_CRIMSON_SYNDICATE_MOLE" in takeaway_prompt
    assert "harbor_ledger_keeper" in takeaway_prompt

    # Verify persisted GET endpoints (list + detail)
    listed = auth_client.get(f"{base}/beta-reader/runs").json()
    assert len(listed["items"]) == 1
    assert listed["items"][0]["status"] == "completed"

    detail = auth_client.get(f"{base}/beta-reader/runs/{run_id}").json()
    assert detail["run"]["status"] == "completed"
    assert detail["run"]["scenes_completed"] == 2
    assert len(detail["notes"]) == 2
    assert detail["notes"][0]["engagement_score"] == 4
    assert len(detail["run"]["takeaway_report"]["missed_reveals"]) == 1
    alt = auth_client.post(f"{base}/what-ifs", json={"name": "New ending"}).json()["id"]
    headers = {"X-Story-Branch": alt}
    assert auth_client.get(f"{base}/beta-reader/runs/{run_id}", headers=headers).status_code == 404


def test_retrying_a_beta_run_reuses_its_report_and_checks_the_lens(auth_client, fake_container):
    base = _seed_two_scenes(auth_client, fake_container)["base"]
    url = f"{base}/beta-reader/runs"
    headers = {"Idempotency-Key": "beta-request"}
    body = {"scope_kind": "whole", "lens": "skeptic"}
    first = auth_client.post(url, json=body, headers=headers)
    assert first.status_code == 202, first.text
    assert auth_client.post(url, json=body, headers=headers).json() == first.json()
    assert (
        auth_client.post(url, json={**body, "lens": "general"}, headers=headers).status_code == 409
    )
    assert len(auth_client.get(url).json()["items"]) == 1
