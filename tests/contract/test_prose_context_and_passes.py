"""Contract tests for ADR-030: three-zone context, adaptive BEFORE window, cast recency cues,
spotlight pins, opt-in beat-plan pre-pass, and repetition check pass."""

from __future__ import annotations

import asyncio

import pytest

from backend.services.scene_checks import CheckNote, CheckNotes
from backend.services.studio_service import BeatPlan
from tests.contract.test_context import _head
from tests.contract.test_context_layers import _context, _items, _scene
from tests.contract.test_god_hand import _world
from tests.contract.test_studio import _save

pytestmark = pytest.mark.contract


def _run(fake_container):
    return asyncio.run(fake_container.job_runner.run_pending())


def test_adaptive_before_window_recency_cues_and_spotlights_over_http(
    auth_client, fake_container
) -> None:
    w = _world(auth_client, fake_container)
    # Long prose in scene 1 (> 500 words across clear paragraphs) so adaptive window is visible.
    para_a = " ".join(f"early{i}" for i in range(180))
    para_b = " ".join(f"middle{i}" for i in range(220))
    para_c = " ".join(f"closing{i}" for i in range(220))
    long_prose = f"{para_a}\n\n{para_b}\n\n{para_c}"

    s1 = _scene(auth_client, w, "Scene 1: Continuous Start", summary="Tobin watches the quay.")
    s2 = _scene(auth_client, w, "Scene 2: Same POV Continuation", summary="Tobin steps forward.")
    # Scene 3 switches POV to Mara -> triggers tighter 250-word BEFORE window.
    s3 = auth_client.post(
        f"{w['base']}/plan",
        json={
            "kind": "scene",
            "title": "Scene 3: POV Switch",
            "summary": "Mara watches from the tower.",
            "refs": [
                {"entity_id": w["mara"], "role": "point_of_view"},
                {"entity_id": w["harbor"], "role": "place"},
            ],
            "expected_revision": _head(auth_client, w),
        },
    ).json()
    assert _save(auth_client, w, s1, long_prose, None).status_code == 200
    assert _save(auth_client, w, s2, long_prose, None).status_code == 200

    # Continuous same-POV scene gets > 250 words (up to 800) snapped cleanly to paragraphs.
    ctx_cont = _context(auth_client, w, s2)
    assert ctx_cont["policy_version"] == "scene-draft/5"
    cont_items = _items(ctx_cont)
    before_cont = cont_items[f"before:{s1['id']}"]
    assert before_cont["words"] > 350
    assert before_cont["zone"] == "active"

    # Cast members seen in scene 1 get the "seen recently" cue in scene 2.
    mara_item = cont_items[f"entity:{w['mara']}"]
    assert mara_item["zone"] == "reference"
    assert "seen recently" in mara_item["text"]

    # POV switch scene falls back to ~250-word BEFORE window.
    ctx_cut = _context(auth_client, w, s3)
    before_cut = _items(ctx_cut)[f"before:{s2['id']}"]
    assert before_cut["words"] <= 280

    # Spotlighting Mara promotes her into Active Scene / SPOTLIGHT without mutating canon.
    put = auth_client.put(
        f"{w['base']}/plan/{s2['id']}/context",
        json={
            "pins": [],
            "excludes": [],
            "spotlights": [f"entity:{w['mara']}"],
            "budget": 12000,
            "include_secrets": False,
            "expected_revision": _head(auth_client, w),
        },
    )
    assert put.status_code == 200, put.text
    updated = put.json()
    spotlighted = _items(updated)[f"entity:{w['mara']}"]
    assert spotlighted["section"] == "spotlight"
    assert spotlighted["zone"] == "active"
    assert spotlighted["spotlighted"] is True
    assert "## Bring into this scene (spotlighted by the author)" in updated["rendered"]

    # Spotlights cannot overlap excludes.
    bad = auth_client.put(
        f"{w['base']}/plan/{s2['id']}/context",
        json={
            "pins": [],
            "excludes": [f"entity:{w['mara']}"],
            "spotlights": [f"entity:{w['mara']}"],
            "budget": 12000,
            "include_secrets": False,
            "expected_revision": _head(auth_client, w),
        },
    )
    assert bad.status_code == 400


def test_beat_plan_prepass_and_repetition_check_pass_over_http(auth_client, fake_container) -> None:
    w = _world(auth_client, fake_container)
    s1 = _scene(auth_client, w, "Scene 1", summary="Tobin counts the lamps.")
    s2 = _scene(auth_client, w, "Scene 2", summary="Mara arrives on the quay.")
    assert (
        _save(
            auth_client,
            w,
            s1,
            "The fog came down over the quay while Tobin counted the lamps.",
            None,
        ).status_code
        == 200
    )

    est_base = auth_client.post(
        f"{w['base']}/plan/{s2['id']}/studio/estimate",
        json={"variants": 1, "words": 400},
    ).json()
    est_plan = auth_client.post(
        f"{w['base']}/plan/{s2['id']}/studio/estimate",
        json={"variants": 1, "words": 400, "beat_plan": True},
    ).json()
    extra = est_plan["total_tokens"] - est_base["total_tokens"]
    assert extra > 0
    estimates = [
        auth_client.post(
            f"{w['base']}/plan/{s2['id']}/studio/estimate",
            json={"variants": 2, "words": 400, "beat_plan": plan},
        ).json()["total_tokens"]
        for plan in [False, True]
    ]
    # Both writers read the guide, but only one planning call is needed.
    assert extra < estimates[1] - estimates[0] < 2 * extra

    # Queue the structured BeatPlan first, then the drafted prose.
    fake_container.ai.queue(
        BeatPlan(
            opening_bridge="Enter on Mara's footsteps rather than repeating the fog.",
            beats=["Mara steps onto the stone quay.", "Tobin greets her quietly."],
            show_details=["Salt on Mara's sleeves"],
            keep_silent=["Tobin counting lamps"],
        )
    )
    fake_container.ai.queue(
        "Mara stepped onto the stone quay with salt crusted on her sleeves. "
        "Tobin nodded once without asking where she had been."
    )
    started = auth_client.post(
        f"{w['base']}/plan/{s2['id']}/studio/drafts",
        json={"variants": 1, "words": 400, "beat_plan": True},
    )
    assert started.status_code == 202, started.text
    (job,) = _run(fake_container)
    assert job.status.value == "succeeded"

    # Two model calls: scene-beat-plan/1 first, then scene-draft/5 containing the beat guide.
    assert len(fake_container.ai.calls) == 2
    plan_call, draft_call = fake_container.ai.calls
    assert plan_call["response_format"] is BeatPlan
    assert "Enter on Mara's footsteps" in draft_call["messages"][1]["content"]
    assert "Keep silent" in draft_call["messages"][1]["content"]
    assert "Background reference" in draft_call["messages"][0]["content"]

    # Now save prose and run the optional repetition check pass.
    prose = (
        "The fog came down over the quay again. "
        "Mara touched her well-known cheek scar, which everyone already knew she had."
    )
    assert _save(auth_client, w, s2, prose, None).status_code == 200
    fake_container.ai.calls.clear()
    fake_container.ai.queue(
        CheckNotes(
            notes=[
                CheckNote(
                    quote="The fog came down over the quay again.",
                    problem="Echoes the opening phrasing of the preceding scene.",
                    suggestion="Cut or replace the repeated fog phrasing.",
                )
            ]
        )
    )
    review = auth_client.post(
        f"{w['base']}/plan/{s2['id']}/studio/reviews",
        json={"passes": ["repetition"]},
    )
    assert review.status_code == 202, review.text
    (rjob,) = _run(fake_container)
    assert rjob.status.value == "succeeded"
    assert len(fake_container.ai.calls) == 1
    assert "Bring into this scene" in fake_container.ai.calls[0]["messages"][0]["content"]

    studio = auth_client.get(f"{w['base']}/plan/{s2['id']}/studio").json()
    notes = studio["assistant"]
    assert len(notes) == 1
    assert notes[0]["check_pass"] == "repetition"
    assert prose[notes[0]["start"] : notes[0]["end"]] == "The fog came down over the quay again."
    assert "Echoes" in notes[0]["message"]


@pytest.mark.parametrize("first_has_pov", [True, False])
def test_switching_to_or_from_an_unassigned_pov_is_a_cut(
    auth_client, fake_container, first_has_pov
):
    w = _world(auth_client, fake_container)
    unassigned = {"refs": [{"entity_id": w["harbor"], "role": "place"}]}
    first = _scene(auth_client, w, "A", **({} if first_has_pov else unassigned))
    second = _scene(auth_client, w, "B", **(unassigned if first_has_pov else {}))
    assert _save(auth_client, w, first, "early " * 300 + "late " * 250, None).status_code == 200
    before = _items(_context(auth_client, w, second))[f"before:{first['id']}"]
    assert "early" not in before["text"]
    assert before["text"].count("late") == 250
