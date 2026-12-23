"""Contract tests for Wave 3A (ADR-031): character voice profiles, harvesting, auditions,
CHARACTER_VOICES context injection, persisted beat sheets, incremental continue drafting,
dual dialogue polish (Mode 1 toggle + Mode 2 surgical patches), and Archive v6 round-trip."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from backend.services.character_voice_service import (
    AuditionCandidate,
    AuditionResult,
    DialoguePolishPatches,
    DialoguePolishPatchItem,
)
from backend.services.studio_service import BeatPlan
from tests.contract.test_context_layers import _context, _items, _scene
from tests.contract.test_god_hand import _world
from tests.contract.test_studio import _save

pytestmark = pytest.mark.contract


def _run(fake_container: Any) -> Any:
    return asyncio.run(fake_container.job_runner.run_pending())


def test_character_voice_crud_harvest_audition_secret_guard_and_zone_c_context(
    auth_client: Any, fake_container: Any
) -> None:
    w = _world(auth_client, fake_container)
    base = w["base"]
    mara = w["mara"]
    tobin = w["tobin"]
    harbor = w["harbor"]

    # Non-Character entity is refused cleanly.
    bad_type = auth_client.get(f"{base}/entities/{harbor}/voice")
    assert bad_type.status_code == 400

    # Save Mara's voice rules (direct author edit, no review gate).
    put = auth_client.put(
        f"{base}/entities/{mara}/voice",
        json={
            "speech_rules": {
                "cadence": "clipped and urgent",
                "vocabulary": "harbour jargon",
                "contractions": "frequent",
                "verbal_tics": "",
                "never_does": "apologizes unnecessarily",
                "notes": " deflects personal questions ",
            }
        },
    )
    assert put.status_code == 200, put.text
    assert put.json()["speech_rules"]["cadence"] == "clipped and urgent"

    # Add an explicit author sample.
    created = auth_client.post(
        f"{base}/entities/{mara}/voice/samples",
        json={
            "line": "Save the speech for the magistrate.",
            "register_tag": "under_pressure",
            "partner_entity_id": tobin,
            "note": "cuts off excuses",
            "pinned": True,
        },
    )
    assert created.status_code == 201, created.text
    sample_id = created.json()["id"]

    # Zero-token scene harvesting finds Mara's tagged spoken line.
    scene = _scene(auth_client, w, "Quay Confrontation", summary="Mara corners Tobin.")
    prose = (
        'Mara stepped under the brass lantern. "Put the manifest back on the barrel," Mara said.\n\n'
        '"Not until the tide turns," Tobin answered.'
    )
    assert _save(auth_client, w, scene, prose, None).status_code == 200
    harvest = auth_client.get(f"{base}/entities/{mara}/voice/harvest")
    assert harvest.status_code == 200, harvest.text
    harvested_lines = [item["line"] for item in harvest.json()["items"]]
    assert "Put the manifest back on the barrel," in harvested_lines or any(
        "Put the manifest back on the barrel" in line for line in harvested_lines
    )

    # AI 2-character banter audition stages candidates as `proposed` and never leaks secrets.
    fake_container.ai.queue(
        AuditionResult(
            candidates=[
                AuditionCandidate(
                    speaker="Mara",
                    line="Drop the key before I lock you in the customs shed.",
                    register_tag="banter",
                    note="blunt ultimatum",
                ),
                AuditionCandidate(
                    speaker="Tobin",
                    line="Careful, inspector, you almost sounded polite.",
                    register_tag="banter",
                    note="dry deflection",
                ),
            ]
        )
    )
    est = auth_client.post(
        f"{base}/entities/{mara}/voice/audition/estimate",
        json={"situation": "Arguing at the customs gate", "partner_entity_id": tobin},
    )
    assert est.status_code == 200 and est.json()["total_tokens"] > 0
    assert est.json()["sending"] is not None
    audition = auth_client.post(
        f"{base}/entities/{mara}/voice/audition",
        json={"situation": "Arguing at the customs gate", "partner_entity_id": tobin},
    )
    assert audition.status_code == 200, audition.text
    auditioned = audition.json()["samples"]
    assert len(auditioned) == 2
    assert all(s["status"] == "proposed" for s in auditioned)
    # Secret fact seeded in _world must NOT appear in the audition prompt.
    last_prompt = " ".join(m["content"] for m in fake_container.ai.calls[-1]["messages"])
    assert "for the author only" not in last_prompt.lower()

    # Context BEFORE keeping auditioned line includes kept sample, NEVER proposed audition line.
    ctx_before = _context(auth_client, w, scene)
    voice_item = _items(ctx_before)[f"voice:{mara}"]
    assert voice_item["section"] == "character_voices"
    assert voice_item["zone"] == "active"
    assert "Save the speech for the magistrate." in voice_item["text"]
    assert "Drop the key before I lock you" not in voice_item["text"]

    # Keeping the proposed audition line promotes it into Zone C CHARACTER_VOICES.
    mara_proposed = next(s for s in auditioned if s["entity_id"] == mara)
    kept_resp = auth_client.patch(
        f"{base}/voice-samples/{mara_proposed['id']}",
        json={"status": "kept"},
    )
    assert kept_resp.status_code == 200
    assert kept_resp.json()["status"] == "kept"
    ctx_after = _context(auth_client, w, scene)
    assert "Drop the key before I lock you" in _items(ctx_after)[f"voice:{mara}"]["text"]

    # Delete original sample cleanly.
    assert auth_client.delete(f"{base}/voice-samples/{sample_id}").status_code == 204


def test_beat_sheet_continue_drafting_dual_dialogue_polish_and_archive_v6(
    auth_client: Any, fake_container: Any, monkeypatch
) -> None:
    w = _world(auth_client, fake_container)
    base = w["base"]
    mara = w["mara"]
    scene = _scene(auth_client, w, "The Salt Gate", summary="Mara presses Tobin for the key.")

    # Seed Mara's voice profile + kept sample so dialogue polish has voice guidance.
    assert (
        auth_client.put(
            f"{base}/entities/{mara}/voice",
            json={"speech_rules": {"cadence": "terse", "never_does": "apologizes"}},
        ).status_code
        == 200
    )
    assert (
        auth_client.post(
            f"{base}/entities/{mara}/voice/samples",
            json={"line": "Hand over the key.", "register_tag": "under_pressure", "pinned": True},
        ).status_code
        == 201
    )

    # Generate and persist a Scene Beat Sheet via scene-beat-plan/2.
    fake_container.ai.queue(
        BeatPlan(
            opening_bridge="Pick up directly in the fog.",
            beats=["Mara blocks the archway.", "Tobin slides the key across the crate."],
            beat_registers=[{"Mara": "under_pressure"}, {"Tobin": "guarded"}],
            show_details=["rust on the iron gate"],
            keep_silent=["childhood history"],
        )
    )
    monkeypatch.setattr(fake_container.settings, "AI_MODEL_CHECK", "role-checker")
    preview = auth_client.post(
        f"{base}/plan/{scene['id']}/studio/beat-sheet/estimate", json={"words": 600}
    )
    assert preview.json()["sending"]["model"] == "role-checker"
    gen = auth_client.post(
        f"{base}/plan/{scene['id']}/studio/beat-sheet/generate",
        json={"words": 600, "direction": "Keep the pace tight.", "save": True},
    )
    assert gen.status_code == 200, gen.text
    sheet = gen.json()["sheet"]
    assert len(sheet["beats"]) == 2
    assert sheet["beats"][0]["speaker_registers"] == {"Mara": "under_pressure"}
    beat1_id = sheet["beats"][0]["id"]
    beat2_id = sheet["beats"][1]["id"]

    # A persisted guide supersedes a requested planning call, including in the estimate.
    endpoint = f"{base}/plan/{scene['id']}/studio/estimate"
    estimate = auth_client.post(
        endpoint, json={"words": 300, "variants": 1, "beat_plan": True}
    ).json()
    one_beat = auth_client.post(
        endpoint, json={"words": 300, "variants": 1, "target_beat_ids": [beat1_id]}
    ).json()
    assert estimate["beat_plan_sending"] is None
    assert estimate["prompt_tokens"] > one_beat["prompt_tokens"]

    # Continue mode refuses an empty scene cleanly.
    bad_cont = auth_client.post(
        f"{base}/plan/{scene['id']}/studio/drafts",
        json={"variants": 1, "words": 300, "mode": "continue"},
    )
    assert bad_cont.status_code == 400

    # Mode 1: Whole-scene draft with polish_voices=True runs draft + dialogue-voice-polish/1.
    fake_container.ai.queue(
        '"I am terribly sorry, Tobin," Mara said politely as she blocked the archway.'
    )
    fake_container.ai.queue('"Move aside, Tobin," Mara snapped, planting herself in the archway.')
    whole_job = auth_client.post(
        f"{base}/plan/{scene['id']}/studio/drafts",
        json={"variants": 1, "words": 300, "polish_voices": True, "target_beat_ids": [beat1_id]},
    )
    assert whole_job.status_code == 202, whole_job.text
    _run(fake_container)
    studio_after_whole = auth_client.get(f"{base}/plan/{scene['id']}/studio").json()
    assert len(studio_after_whole["drafts"]) == 1
    whole_draft = studio_after_whole["drafts"][0]
    assert whole_draft["draft_mode"] == "whole"
    assert "Move aside, Tobin" in whole_draft["content"]

    # Keep the whole draft -> becomes version 1 and marks beat 1 drafted.
    keep_whole = auth_client.post(
        f"{base}/drafts/{whole_draft['id']}/keep",
        json={"base_version_id": studio_after_whole["version_id"]},
    )
    assert keep_whole.status_code == 200, keep_whole.text
    v1_id = keep_whole.json()["version_id"]
    sheet_mid = auth_client.get(f"{base}/plan/{scene['id']}/studio/beat-sheet").json()
    assert sheet_mid["beats"][0]["status"] == "drafted"
    assert sheet_mid["beats"][1]["status"] == "planned"

    # Continue / Next beat mode appends onto saved prose without overwriting and marks beat 2 drafted.
    fake_container.ai.queue('Tobin slid the brass key across the wet crate. "Take it, then."')
    cont_job = auth_client.post(
        f"{base}/plan/{scene['id']}/studio/drafts",
        json={
            "variants": 1,
            "words": 250,
            "mode": "continue",
            "target_beat_ids": [beat2_id],
        },
    )
    assert cont_job.status_code == 202, cont_job.text
    _run(fake_container)
    studio_after_cont = auth_client.get(f"{base}/plan/{scene['id']}/studio").json()
    cont_draft = studio_after_cont["drafts"][0]
    assert cont_draft["draft_mode"] == "continue"
    assert cont_draft["target_beat_ids"] == [beat2_id]

    keep_cont = auth_client.post(
        f"{base}/drafts/{cont_draft['id']}/keep",
        json={"base_version_id": v1_id},
    )
    assert keep_cont.status_code == 200, keep_cont.text
    appended_text = keep_cont.json()["content"]
    assert "Move aside, Tobin" in appended_text
    assert "Tobin slid the brass key across the wet crate." in appended_text
    assert len(keep_cont.json()["versions"]) == 2
    sheet_done = auth_client.get(f"{base}/plan/{scene['id']}/studio/beat-sheet").json()
    assert sheet_done["beats"][1]["status"] == "drafted"

    # Mode 2: On-demand surgical dialogue voice polish creates an InlineComment + InlinePatch.
    fake_container.ai.queue(
        DialoguePolishPatches(
            summary="Tightened Mara's opening command.",
            patches=[
                DialoguePolishPatchItem(
                    quote='"Move aside, Tobin," Mara snapped',
                    replacement='"Out of the way, Tobin," Mara clipped',
                    speaker="Mara",
                    reason="Matches clipped harbour cadence.",
                )
            ],
        )
    )
    polished = auth_client.post(f"{base}/plan/{scene['id']}/studio/polish-voices")
    assert polished.status_code == 200, polished.text
    p_data = polished.json()
    assert p_data["comment_id"] is not None
    assert len(p_data["patches"]) == 1
    assert p_data["patches"][0]["replacement"] == '"Out of the way, Tobin," Mara clipped'

    # Archive v6 exports and restores voice profiles, kept samples, and scene beat sheets.
    exported = auth_client.post(f"{base}/archive/export").json()
    assert exported["format_version"] == "6"
    assert len(exported["character_voices"]) == 1
    assert len(exported["character_voice_samples"]) == 1
    assert len(exported["scene_beat_sheets"]) == 1

    ws = fake_container.settings.AUTH_LOCAL_WORKSPACE_ID

    async def _verify_restore() -> None:
        restored = await fake_container.archive_service.import_project(ws, "restored_v6", exported)
        assert restored["character_voices"] == 1
        assert restored["character_voice_samples"] == 1
        assert restored["scene_beat_sheets"] == 1
        profiles = await fake_container.character_voice_store.list_profiles(ws, "restored_v6")
        samples = await fake_container.character_voice_store.list_samples(ws, "restored_v6")
        sheets = await fake_container.character_voice_store.list_beat_sheets(ws, "restored_v6")
        assert len(profiles) == 1 and profiles[0].speech_rules.cadence == "terse"
        assert len(samples) == 1 and samples[0].line == "Hand over the key."
        assert len(sheets) == 1 and len(sheets[0].beats) == 2

    asyncio.run(_verify_restore())
