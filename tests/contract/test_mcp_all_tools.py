"""Exhaustive contract coverage for ALL 59 MCP tools, ALL 6 resources, and Wave 3E security invariants."""

from __future__ import annotations

import json

import pytest

from backend.api.mcp_tools import ALL_TOOLS
from backend.domain.beta_reader import (
    BetaSceneReaction,
    BetaTakeawayReport,
    ReaderMentalModel,
)
from backend.domain.research import ResearchHit
from backend.domain.visuals import (
    LoraAdapter,
    LoraScopeKind,
    LoraStatus,
    ThemeId,
    VisualDraft,
    VisualDraftStatus,
    VisualTask,
)
from backend.domain.world_research import (
    SourceReliabilityTier,
    SynthesizedPlace,
    SynthesizedWorldDossier,
)
from backend.services.character_voice_prompts import (
    AuditionCandidate,
    AuditionResult,
    DialoguePolishPatches,
    DialoguePolishPatchItem,
)
from backend.services.studio_service import BeatPlan
from tests.contract.test_mcp import _call, _make_key, _project, _rpc, _sample_story

pytestmark = pytest.mark.contract


@pytest.mark.asyncio
async def test_all_59_mcp_tools_and_all_resources_against_non_empty_fixtures(
    auth_client, fake_container
) -> None:
    """Invoke every registered MCP tool and resource against populated story state with zero crashes."""
    names = _sample_story(auth_client, fake_container)
    project_id = _project(fake_container)
    base = f"/api/v1/projects/{project_id}"
    ines_id = names["Ines Varga"]
    rooke_id = names["Captain Rooke"]

    # Populate story state: source text, rule, scene with dialogue + [TK], unmet character, belief
    unmet = auth_client.post(
        f"{base}/entities",
        json={"type": "Character", "name": "Secret Broker", "expected_revision": 1},
    )
    assert unmet.status_code == 201, unmet.text
    head = 2

    assert auth_client.put(f"{base}/timeline/unit", json={"unit": "hour"}).status_code == 200
    north = auth_client.post(
        f"{base}/entities",
        json={"type": "Location", "name": "North Pier", "expected_revision": head},
    )
    assert north.status_code == 201, north.text
    north_id = north.json()["id"]
    head += 1

    south = auth_client.post(
        f"{base}/entities",
        json={"type": "Location", "name": "South Lighthouse", "expected_revision": head},
    )
    assert south.status_code == 201, south.text
    south_id = south.json()["id"]
    head += 1

    scene = auth_client.post(
        f"{base}/plan",
        json={
            "kind": "scene",
            "title": "Foggy Quay",
            "refs": [
                {"entity_id": ines_id, "role": "point_of_view"},
                {"entity_id": rooke_id, "role": "participant"},
                {"entity_id": north_id, "role": "place"},
            ],
            "expected_revision": head,
        },
    )
    assert scene.status_code == 201, scene.text
    scene_id = scene.json()["id"]
    head += 1

    assert (
        auth_client.put(
            f"{base}/plan/{scene_id}/when",
            json={"when": {"kind": "at", "at": 10}, "expected_revision": head},
        ).status_code
        == 200
    )
    head += 1

    scene_conflict = auth_client.post(
        f"{base}/plan",
        json={
            "kind": "scene",
            "title": "South Watch",
            "refs": [
                {"entity_id": ines_id, "role": "participant"},
                {"entity_id": south_id, "role": "place"},
            ],
            "expected_revision": head,
        },
    )
    assert scene_conflict.status_code == 201, scene_conflict.text
    scene_conflict_id = scene_conflict.json()["id"]
    head += 1

    assert (
        auth_client.put(
            f"{base}/plan/{scene_conflict_id}/when",
            json={"when": {"kind": "at", "at": 10}, "expected_revision": head},
        ).status_code
        == 200
    )
    head += 1

    rule = auth_client.post(
        f"{base}/rules",
        json={
            "title": "Every faction needs a member",
            "sentence": "Every faction must have at least one member.",
            "body": {
                "applies_to": {"type": "Faction"},
                "checks": [
                    {
                        "kind": "at_least",
                        "count": 1,
                        "pattern": {"predicate": "MEMBER_OF", "direction": "in"},
                    }
                ],
            },
        },
    )
    assert rule.status_code == 201, rule.text

    src = auth_client.post(
        f"{base}/texts",
        json={
            "title": "Harbor Notes",
            "kind": "paste",
            "content": "Ines checked the brass customs ledger at low tide.",
        },
    )
    assert src.status_code == 201, src.text

    assert (
        auth_client.put(
            f"{base}/research/settings",
            json={"enabled": True},
        ).status_code
        == 200
    )

    from backend.domain.research import FetchedPage, ResearchProvider

    await fake_container.research_store.set_workspace_settings(
        "local-workspace",
        provider=ResearchProvider.BRAVE,
        allow_native_search=False,
        api_key="test-brave-key",
    )

    class _FakeResearchAdapter:
        async def search(self, *, provider: str, query: str, api_key: str, limit: int = 5):
            return [
                ResearchHit(
                    title="Exeter Quay Archives",
                    url="https://example.org/exeter-quay",
                    snippet="Red sandstone wharves along the canal basin.",
                    provider=provider,
                )
            ]

        async def fetch_page(self, url: str):
            excerpt = "Red sandstone wharves built in the 17th century."
            return FetchedPage(
                url=url,
                title="Exeter Quay Archives",
                excerpt=excerpt,
                fenced_excerpt=excerpt,
                truncated=False,
            )

    fake_container.research_service._adapter = _FakeResearchAdapter()

    # Full-scope owner access key so every tool can be exercised
    full_scopes = [
        "read_only",
        "suggest_canon",
        "studio_write",
        "research_and_jobs",
        "manage_projects",
        "commit_canon",
    ]
    key, key_meta = _make_key(
        auth_client, name="All-Tool Auditor", scopes=full_scopes, expires_in_days=30
    )

    called: set[str] = set()

    def run_tool(name: str, args: dict | None = None, *, expect_ok: bool = True) -> dict:
        called.add(name)
        res = _call(auth_client, key, name, args or {})
        if expect_ok:
            assert res["isError"] is False, f"{name} failed: {res}"
            return res["structuredContent"]
        return res

    # --- 1. Studio writes & voice/beat setup ---
    saved = run_tool(
        "save_scene_text",
        {
            "scene_id": scene_id,
            "content": 'Ines said, "Check the mooring bell [TK: verify tide]." Rooke nodded.',
        },
    )
    assert saved["version_id"]

    patched = run_tool(
        "propose_prose_patch",
        {
            "scene_id": scene_id,
            "quote": "Rooke nodded.",
            "replacement": "Captain Rooke gave a curt nod.",
            "reason": "Sharpen beat",
        },
    )
    assert patched["patch_id"]

    comment = run_tool(
        "add_inline_comment",
        {
            "target_kind": "scene",
            "target_id": scene_id,
            "body": "Echo the brass bell later.",
            "comment_kind": "ripple",
        },
    )
    comment_id = comment["comment_id"]

    resolved = run_tool(
        "resolve_inline_comment",
        {"comment_id": comment_id, "status": "resolved"},
    )
    assert resolved["status"] == "resolved"

    beats = run_tool(
        "upsert_beat_sheet",
        {
            "scene_id": scene_id,
            "opening_bridge": "Mist clings to the quay.",
            "beats": [{"id": "b1", "text": "Ines inspects the mooring chain."}],
        },
    )
    assert beats["beats"] == 1

    voice = run_tool(
        "upsert_character_voice",
        {
            "entity_id": ines_id,
            "speech_rules": {"cadence": "clipped and brisk", "vocabulary": "maritime"},
        },
    )
    assert voice["profile_id"]

    added_sample = run_tool(
        "manage_voice_sample",
        {
            "entity_id": ines_id,
            "action": "add",
            "line": "Save the speeches for the magistrate.",
            "register_tag": "under_pressure",
            "note": "Deflects emotion",
        },
    )
    sample_id = added_sample["sample_id"]
    # Also exercise non-add actions (pin + delete) that previously crashed with 5-arg TypeError
    pinned = run_tool(
        "manage_voice_sample",
        {"entity_id": ines_id, "action": "pin", "sample_id": sample_id},
    )
    assert pinned["pinned"] is True

    harvested = run_tool("harvest_voice_samples", {"entity_id": ines_id, "limit": 10})
    assert "samples" in harvested

    # --- 2. Suggest, review, commit & revert ---
    suggested = run_tool(
        "suggest_changes",
        {
            "changes": [
                {
                    "op": "create_entity",
                    "id": "tmp:clara",
                    "type": "Character",
                    "name": "Clara Reed",
                }
            ],
            "note": "Add harbormaster Clara Reed",
        },
    )
    proposal_id = suggested["proposal_id"]

    # Impact preview against pending proposal
    impact = run_tool("impact_preview", {"mutation_id": proposal_id})
    assert "summary" in impact or "records" in impact or "story" in impact

    reviewed = run_tool(
        "review_proposal",
        {"proposal_id": proposal_id, "decision": "approve", "note": "Looks right"},
    )
    assert reviewed["machine_approved"] is True

    committed = run_tool("commit_proposal", {"proposal_id": proposal_id})
    rev_clara = committed["revision"]

    reverted = run_tool(
        "revert_commit",
        {"from_revision": rev_clara - 1, "to_revision": rev_clara, "note": "Undo Clara"},
    )
    assert reverted["machine_approved"] is True
    assert "non_invertible_changes" in reverted

    # --- 3. Research, world dossier, AI & background job tools ---
    search_res = run_tool("web_research_search", {"query": "Exeter Quay", "limit": 3})
    assert len(search_res["hits"]) == 1

    fetch_res = run_tool("web_research_fetch", {"url": "https://example.org/exeter-quay"})
    assert "sandstone" in fetch_res["excerpt"]

    note_res = run_tool(
        "save_research_note",
        {
            "query": "Exeter Quay",
            "url": "https://example.org/exeter-quay",
            "title": "Exeter Quay Archives",
            "excerpt": "Red sandstone wharves.",
            "provider": "brave",
        },
    )
    assert note_res["note_id"]

    fake_container.ai.queue(
        SynthesizedWorldDossier(
            summary="Tidal red-sandstone port.",
            places=[
                SynthesizedPlace(
                    key="tidestone_quay",
                    real_world_name="Exeter Quay",
                    fictional_name="Tidestone Quay",
                    kind="harbor",
                    summary="Red sandstone wharves.",
                    reliability_tier=SourceReliabilityTier.GAZETTEER,
                )
            ],
        )
    )
    dossier_started = run_tool(
        "run_world_research_dossier",
        {
            "anchor_query": "Exeter, Devon",
            "parallelism_mode": "fictional_parallel",
            "effort": "quick",
        },
    )
    dossier_id = dossier_started["dossier_id"]
    dossier_job_id = dossier_started["job_id"]
    assert await fake_container.job_runner.run_once() is not None

    seeded = run_tool("seed_world_dossier_to_review", {"dossier_id": dossier_id})
    assert seeded["proposal_id"]

    fake_container.ai.queue(
        BeatPlan(
            opening_bridge="Fog lifts off the harbor.",
            beats=["Ines checks the chain.", "Rooke warns her of the patrol."],
        )
    )
    gen_beats = run_tool("generate_beat_sheet", {"scene_id": scene_id})
    assert len(gen_beats["beats"]) == 2

    fake_container.ai.queue(
        DialoguePolishPatches(
            summary="Tightened Ines's warning.",
            patches=[
                DialoguePolishPatchItem(
                    quote='"Check the mooring bell [TK: verify tide]."',
                    replacement='"Check the bell [TK: verify tide]."',
                    speaker="Ines Varga",
                    reason="Clipped cadence",
                )
            ],
        )
    )
    polished = run_tool("polish_scene_voices", {"scene_id": scene_id})
    assert len(polished["patches"]) == 1

    fake_container.ai.queue(
        AuditionResult(
            candidates=[
                AuditionCandidate(
                    speaker="Ines Varga",
                    line="Leave the ledger. We cast off now.",
                    register_tag="under_pressure",
                    note="Clipped command",
                )
            ]
        )
    )
    auditioned = run_tool(
        "audition_character_voice",
        {
            "entity_id": ines_id,
            "situation": "Cornered on the foggy quay",
            "registers": ["under_pressure"],
        },
    )
    assert len(auditioned["samples"]) == 1

    draft_started = run_tool(
        "draft_scene",
        {"scene_id": scene_id, "words": 400, "variants": 1, "mode": "whole"},
    )
    draft_job_id = draft_started["job_id"]
    cancelled = run_tool("cancel_job", {"job_id": draft_job_id})
    assert cancelled["job_id"] == draft_job_id

    audit_started = run_tool("run_deep_audit", {"scene_id": scene_id, "passes": ["continuity"]})
    assert audit_started["job_id"]
    run_tool("cancel_job", {"job_id": audit_started["job_id"]})

    subagent_started = run_tool(
        "run_subagent_audit",
        {"scene_ids": [scene_id], "dimensions": ["pov"]},
    )
    assert subagent_started["bundles"] >= 1
    run_tool("cancel_job", {"job_id": subagent_started["job_id"]})

    readback_started = run_tool("run_readback_extract", {"scene_id": scene_id})
    assert readback_started["job_id"]
    run_tool("cancel_job", {"job_id": readback_started["job_id"]})

    fake_container.ai.queue(
        BetaSceneReaction(
            summary_reaction="Atmospheric harbor opening; Ines watches the tide closely.",
            emotional_arc="Rising suspicion",
            questions_raised=["What is the mooring bell warning about?"],
            predictions=["A patrol ship will arrive before low tide."],
            confusion_points=[],
            highlights=["Brass mooring bell"],
            engagement_score=4,
            updated_mental_model=ReaderMentalModel(
                known_characters=["Ines Varga", "Captain Rooke"],
                believed_facts=["Ines expects trouble at the quay."],
                open_questions=["What is the mooring bell warning about?"],
                suspected_twists=[],
                emotional_state="Intrigued",
            ),
        )
    )
    fake_container.ai.queue(
        BetaTakeawayReport(
            missed_reveals=[],
            telegraphed_twists=[],
            landed_reveals=[],
            unintended_confusions=[],
            overall_verdict="Tense, economical harbor opening.",
        )
    )
    beta_started = run_tool("run_beta_reader", {"scope_kind": "whole", "lens": "skeptic"})
    beta_run_id = beta_started["run_id"]
    assert await fake_container.job_runner.run_once() is not None

    what_if_agent = run_tool(
        "run_what_if_agent",
        {"goal": "Test what happens if Ines keeps the ledger.", "max_rounds": 1},
    )
    assert what_if_agent["job_id"]
    run_tool("cancel_job", {"job_id": what_if_agent["job_id"]})

    await fake_container.gpu_routing.save_site_setup(
        base_url="https://gpu.example.org",
        enabled=True,
        daily_image_quota=10,
        daily_lora_quota=2,
    )
    visual_started = run_tool(
        "generate_visual_draft",
        {"target_kind": "entity", "target_id": ines_id, "task": "portrait"},
    )
    assert visual_started["job_id"]
    run_tool("cancel_job", {"job_id": visual_started["job_id"]})
    await fake_container.gpu_store.save_draft(
        VisualDraft(
            workspace_id="local-workspace",
            project_id=project_id,
            id="vd_ines_1",
            target_kind="entity",
            target_id=ines_id,
            task=VisualTask.PORTRAIT,
            theme_id=ThemeId.PAINTERLY,
            status=VisualDraftStatus.READY,
            prompt_text="Portrait of Ines Varga on a foggy quay",
        )
    )
    await fake_container.gpu_store.save_adapter(
        LoraAdapter(
            workspace_id="local-workspace",
            project_id=project_id,
            id="lora_ines_1",
            dataset_id=None,
            entity_id=ines_id,
            scope_kind=LoraScopeKind.CHARACTER,
            name="Ines Portrait",
            trigger_word="ne_ines_01",
            theme_id=ThemeId.PAINTERLY,
            base_checkpoint="sdxl",
            status=LoraStatus.ACTIVE,
        )
    )

    # --- 4. Project / What-If / Manuscript admin tools ---
    # create_story cleanly refuses in single-story local mode (no crash)
    created_story = run_tool(
        "create_story", {"name": "Second Book", "slug": "second-book"}, expect_ok=False
    )
    assert created_story["isError"] is True
    assert "hosted" in created_story["content"][0]["text"].lower()

    wi = run_tool("create_what_if", {"name": "Storm Night"})
    branch_id = wi["branch_id"]
    compared = run_tool("compare_what_if", {"branch_id": branch_id})
    assert "in_what_if" in compared and "in_main" in compared and "conflicts" in compared

    compiled = run_tool("compile_manuscript", {"format": "markdown", "tk_mode": "strip"})
    assert "Check the mooring bell" in compiled["content"]

    # --- 5. All 28 Read tools (base + extended) ---
    assert run_tool("list_stories")["stories"]
    assert run_tool("search_entries", {"query": "Ines"})["entries"]
    assert run_tool("read_entry", {"entry_id": ines_id})["entry"]["name"] == "Ines Varga"
    assert run_tool("list_plan")["items"]
    assert run_tool("read_scene", {"scene_id": scene_id})["text"]["content"]
    assert "placed" in run_tool("timeline")
    assert run_tool("record_history", {"record_type": "entity", "record_id": ines_id})["changes"]
    assert "waiting" in run_tool("open_reviews")
    assert run_tool("get_scene_context", {"scene_id": scene_id})["budget"] >= 0
    assert run_tool("search_passages", {"query": "customs ledger"})["hits"]
    assert run_tool("list_rules")["rules"]
    checks = run_tool("run_checks", {"scene_id": scene_id})
    assert checks["count"] >= 1 and checks["findings"]
    assert run_tool("list_comments")["comments"]
    assert run_tool("list_comments", {"target_kind": "scene", "target_id": scene_id})["comments"]
    assert run_tool("get_revision_inbox")["counts"]["tk_markers"] >= 1
    assert run_tool("get_pacing")["pov_balance"] is not None
    assert run_tool("list_what_ifs")["what_ifs"]
    assert run_tool("list_research_notes")["notes"]
    dossier_one = run_tool("get_world_dossier", {"dossier_id": dossier_id})
    assert dossier_one["dossier"]["id"] == dossier_id
    assert dossier_one["dossier"]["content"]["places"]
    dossier_list = run_tool("get_world_dossier", {})
    assert dossier_list["dossiers"] and dossier_list["dossiers"][0]["places"] >= 1
    pmap = run_tool("get_parallel_map")
    assert pmap["mappings"] and pmap["mappings"][0]["fictional_name"] == "Tidestone Quay"
    assert run_tool("get_character_voice", {"entity_id": ines_id})["profile_id"]
    assert run_tool("get_beat_sheet", {"scene_id": scene_id})["sheet"]["beats"]
    assert run_tool("list_beta_runs")["runs"]
    beta_detail = run_tool("get_beta_run", {"run_id": beta_run_id})
    assert beta_detail["run"]["id"] == beta_run_id
    assert beta_detail["notes"] and beta_detail["run"]["takeaway"]
    visuals = run_tool("list_visuals_and_loras")
    assert visuals["style"] and visuals["drafts"] and visuals["loras"]
    assert run_tool("list_jobs")["jobs"]
    assert run_tool("get_job_status", {"job_id": dossier_job_id})["job"]["id"] == dossier_job_id

    # Assert 100% tool coverage — not a single tool missed!
    assert called == set(ALL_TOOLS.keys()), f"Untested MCP tools: {set(ALL_TOOLS.keys()) - called}"

    # --- 6. All 6 MCP resources ---
    for uri in (
        "novel://stories",
        f"novel://stories/{project_id}/bible",
        f"novel://stories/{project_id}/bible?as_known_by={rooke_id}",
        f"novel://stories/{project_id}/plan",
        f"novel://stories/{project_id}/manuscript",
        f"novel://stories/{project_id}/revision-inbox",
        f"novel://stories/{project_id}/dossiers/{dossier_id}",
    ):
        resp = _rpc(auth_client, key, "resources/read", {"uri": uri})
        assert resp.status_code == 200, f"Resource {uri} failed: {resp.text}"
        body = resp.json()
        assert "result" in body, f"Resource {uri} returned error: {body}"
        text = body["result"]["contents"][0]["text"]
        if "as_known_by=" in uri:
            parsed_pov = json.loads(text)
            assert "Secret Broker" not in text
            assert "known_facts" in parsed_pov and "beliefs" in parsed_pov
        if uri.endswith("/plan"):
            assert json.loads(text)["items"]

    # Clean up sample via delete action as well
    deleted = run_tool(
        "manage_voice_sample",
        {"entity_id": ines_id, "action": "delete", "sample_id": sample_id},
    )
    assert deleted["deleted"] is True


def test_mcp_per_key_session_cap_revocation_teardown_and_commit_approval_gate(
    auth_client, fake_container
) -> None:
    """Verify per-key session isolation, instant revocation teardown, and no unapproved commit bypass."""
    _sample_story(auth_client, fake_container)
    project_id = _project(fake_container)
    base = f"/api/v1/projects/{project_id}"

    key_a, key_a_meta = _make_key(auth_client, name="Key A", scopes=["read_only"])
    key_b, _ = _make_key(auth_client, name="Key B", scopes=["read_only"])

    # Key B opens a stateful session
    init_b = _rpc(
        auth_client,
        key_b,
        "initialize",
        {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "b"}},
    )
    assert init_b.status_code == 200
    sid_b = init_b.headers["mcp-session-id"]

    # Key A opens 8 sessions (MAX_SESSIONS_PER_KEY); a 9th evicts Key A's OWN oldest session, never Key B!
    sids_a: list[str] = []
    for _ in range(8):
        resp = _rpc(
            auth_client,
            key_a,
            "initialize",
            {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "a"}},
        )
        assert resp.status_code == 200
        sids_a.append(resp.headers["mcp-session-id"])

    ninth = _rpc(
        auth_client,
        key_a,
        "initialize",
        {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "a"}},
    )
    assert ninth.status_code == 200
    sids_a.append(ninth.headers["mcp-session-id"])
    # Key A's oldest session was evicted to stay within MAX_SESSIONS_PER_KEY
    assert (
        fake_container.mcp_sessions.get(
            sids_a[0], key_id=key_a_meta["id"], workspace_id="local-workspace"
        )
        is None
    )

    # Key B's session is completely untouched!
    still_alive = _rpc(
        auth_client,
        key_b,
        "tools/list",
        headers={"Mcp-Session-Id": sid_b, "MCP-Protocol-Version": "2025-11-25"},
    )
    assert still_alive.status_code == 200

    # Revoking Key A tears down all live sessions for Key A immediately
    rev = auth_client.post(f"/api/v1/access-keys/{key_a_meta['id']}/revoke")
    assert rev.status_code in (200, 204)
    assert (
        fake_container.mcp_sessions.get(
            sids_a[-1], key_id=key_a_meta["id"], workspace_id="local-workspace"
        )
        is None
    )

    # commit_proposal MUST refuse an unapproved author draft unless approve_if_pending=True
    commit_key, commit_meta = _make_key(
        auth_client,
        name="Committer",
        scopes=["read_only", "suggest_canon", "commit_canon"],
        expires_in_days=30,
    )
    draft_resp = auth_client.post(
        f"{base}/mutations",
        json={
            "expected_revision": 1,
            "operations": [
                {
                    "op": "create_entity",
                    "id": "tmp:unapproved",
                    "type": "Character",
                    "name": "Unapproved Character",
                }
            ],
        },
    )
    assert draft_resp.status_code == 201, draft_resp.text
    draft_id = draft_resp.json()["id"]

    refused = _call(auth_client, commit_key, "commit_proposal", {"proposal_id": draft_id})
    assert refused["isError"] is True
    assert "approve_if_pending" in refused["content"][0]["text"]

    # Now commit with approve_if_pending=True -> records honest machine_approved provenance!
    approved_commit = _call(
        auth_client,
        commit_key,
        "commit_proposal",
        {"proposal_id": draft_id, "approve_if_pending": True, "note": "Approved via MCP"},
    )
    assert approved_commit["isError"] is False, approved_commit
    assert approved_commit["structuredContent"]["machine_approved"] is True
    assert approved_commit["structuredContent"]["approved_by_key_id"] == commit_meta["id"]
