"""Contract & security tests for Full Remote-Control Stateful SSE MCP (ADR-033, MCP-001)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.api import mcp
from backend.domain.identity import Role
from backend.domain.world_research import (
    SourceReliabilityTier,
    SynthesizedPlace,
    SynthesizedWorldDossier,
)
from tests.contract.test_mcp import _call, _make_key, _project, _rpc, _sample_story

pytestmark = pytest.mark.contract


def _parse_sse(raw: str) -> list[dict]:
    frames: list[dict] = []
    for block in raw.split("\n\n"):
        for line in block.splitlines():
            if line.startswith("data: "):
                frames.append(json.loads(line[6:]))
    return frames


@pytest.mark.asyncio
async def test_sse_progress_arrives_before_the_tool_finishes(monkeypatch) -> None:
    resume = asyncio.Event()
    service = SimpleNamespace(record_use=AsyncMock())
    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(container=SimpleNamespace(access_key_service=service))
        )
    )
    caller = SimpleNamespace(key=SimpleNamespace(id="key", workspace_id="workspace"))

    async def slow_tool(request, caller, params, progress_cb):
        await progress_cb(1, 2, "Started")
        await resume.wait()
        return {"isError": False}, "slow_tool", False

    monkeypatch.setattr(mcp, "_call_tool", slow_tool)
    async with asyncio.timeout(3):
        response = await mcp._stream_tool_call(
            request, caller, 42, {}, modern=False, session_id=None
        )
        stream = response.body_iterator
        first = await anext(stream)
        assert _parse_sse(first.decode())[0]["method"] == "notifications/progress"
        service.record_use.assert_not_awaited()
        resume.set()
        remaining = [frame async for frame in stream]
    assert _parse_sse(remaining[0].decode())[0]["result"] == {"isError": False}
    service.record_use.assert_awaited_once()


@pytest.mark.asyncio
async def test_stateful_sse_sessions_progress_streaming_and_durable_job_recovery(
    auth_client, fake_container
) -> None:
    _sample_story(auth_client, fake_container)
    project_id = _project(fake_container)
    # Turn on opt-in web research for the story
    assert (
        auth_client.put(
            f"/api/v1/projects/{project_id}/research/settings", json={"enabled": True}
        ).status_code
        == 200
    )

    key, key_meta = _make_key(
        auth_client,
        name="Stateful Agent",
        scopes=["read_only", "research_and_jobs"],
        expires_in_days=90,
    )
    other_key, _ = _make_key(auth_client, name="Other Key", scopes=["read_only"])

    # 1. Stateful initialize -> returns Mcp-Session-Id & full capabilities
    init = _rpc(
        auth_client,
        key,
        "initialize",
        {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "claude"}},
        headers={"Mcp-Session-Mode": "stateful"},
    )
    assert init.status_code == 200, init.text
    sid = init.headers.get("mcp-session-id")
    assert sid and sid.startswith("mcps_")
    caps = init.json()["result"]["capabilities"]
    assert "tools" in caps and "resources" in caps and "prompts" in caps

    # 2. GET /mcp opens SSE stream for owning key, refuses foreign key & unauthenticated
    assert auth_client.get("/mcp").status_code == 401
    hijack = auth_client.get(
        "/mcp", headers={"Authorization": f"Bearer {other_key}", "Mcp-Session-Id": sid}
    )
    assert hijack.status_code == 404
    stream_resp = auth_client.get(
        "/mcp", headers={"Authorization": f"Bearer {key}", "Mcp-Session-Id": sid}
    )
    assert stream_resp.status_code == 200
    assert "text/event-stream" in stream_resp.headers["content-type"]
    assert ": mcp-session-ready" in stream_resp.text

    # 3. Call durable world research tool with progressToken -> streams notifications/progress + final response!
    fake_container.ai.queue(
        SynthesizedWorldDossier(
            summary="Coastal river port.",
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
        )
    )
    sse_resp = auth_client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 42,
            "method": "tools/call",
            "params": {
                "name": "run_world_research_dossier",
                "arguments": {
                    "anchor_query": "Exeter, Devon",
                    "parallelism_mode": "fictional_parallel",
                    "effort": "quick",
                },
                "_meta": {"progressToken": "tok_wrd_1"},
            },
        },
        headers={
            "Authorization": f"Bearer {key}",
            "Accept": "text/event-stream",
            "Mcp-Session-Id": sid,
        },
    )
    assert sse_resp.status_code == 200, sse_resp.text
    assert "text/event-stream" in sse_resp.headers["content-type"]
    frames = _parse_sse(sse_resp.text)
    progress_frames = [f for f in frames if f.get("method") == "notifications/progress"]
    final_frames = [f for f in frames if f.get("id") == 42]
    assert len(progress_frames) >= 1
    assert progress_frames[0]["params"]["progressToken"] == "tok_wrd_1"
    assert "job_" in progress_frames[0]["params"]["message"]
    assert len(final_frames) == 1
    structured = final_frames[0]["result"]["structuredContent"]
    job_id = structured["job_id"]
    dossier_id = structured["dossier_id"]

    # 4. Simulate SSE disconnect -> durable job finishes and client recovers via get_job_status & dossier resource!
    ran = await fake_container.job_runner.run_once()
    assert ran is not None
    status_res = _call(auth_client, key, "get_job_status", {"job_id": job_id})
    assert status_res["isError"] is False
    assert status_res["structuredContent"]["job"]["status"] == "succeeded"

    dossier_res = _call(auth_client, key, "get_world_dossier", {"dossier_id": dossier_id})
    assert dossier_res["isError"] is False
    assert dossier_res["structuredContent"]["dossier"]["status"] == "draft"

    # 5. DELETE /mcp terminates session; subsequent use returns 404
    closed = auth_client.delete(
        "/mcp", headers={"Authorization": f"Bearer {key}", "Mcp-Session-Id": sid}
    )
    assert closed.status_code == 204
    after_close = _rpc(
        auth_client,
        key,
        "tools/list",
        headers={"Mcp-Session-Id": sid},
    )
    assert after_close.status_code == 404

    # 6. Revoking a key immediately kills an open session on the very next call!
    init2 = _rpc(
        auth_client,
        key,
        "initialize",
        {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "c"}},
        headers={"Mcp-Session-Mode": "stateful"},
    )
    sid2 = init2.headers["mcp-session-id"]
    assert auth_client.post(f"/api/v1/access-keys/{key_meta['id']}/revoke").status_code == 200
    revoked_call = _rpc(auth_client, key, "tools/list", headers={"Mcp-Session-Id": sid2})
    assert revoked_call.status_code == 401


def test_granular_scopes_studio_manage_projects_and_owner_commit_canon_provenance(
    auth_client, fake_container
) -> None:
    names = _sample_story(auth_client, fake_container)
    project_id = _project(fake_container)
    base = f"/api/v1/projects/{project_id}"

    # Create a scene so we can exercise studio_write & manage_projects
    scene = auth_client.post(
        f"{base}/plan", json={"kind": "scene", "title": "Foggy Wharf", "expected_revision": 1}
    ).json()
    scene_id = scene["id"]

    # 1. TTL caps enforced per scope: commit_canon <= 30d, research_and_jobs/manage_projects <= 180d
    too_long_commit = auth_client.post(
        "/api/v1/access-keys",
        json={"name": "Too long commit", "scopes": ["commit_canon"], "expires_in_days": 31},
    )
    assert too_long_commit.status_code == 400

    too_long_manage = auth_client.post(
        "/api/v1/access-keys",
        json={"name": "Too long manage", "scopes": ["manage_projects"], "expires_in_days": 181},
    )
    assert too_long_manage.status_code == 400

    # 2. Scope isolation checks
    read_key, _ = _make_key(auth_client, name="Reader", scopes=["read_only"])
    studio_key, _ = _make_key(auth_client, name="Studio", scopes=["read_only", "studio_write"])
    manage_key, _ = _make_key(
        auth_client, name="Manager", scopes=["read_only", "manage_projects"], expires_in_days=60
    )
    commit_key, commit_meta = _make_key(
        auth_client,
        name="Owner Committer",
        scopes=[
            "read_only",
            "suggest_canon",
            "studio_write",
            "research_and_jobs",
            "manage_projects",
            "commit_canon",
        ],
        expires_in_days=30,
    )
    assert set(commit_meta["scopes"]) == {
        "read_only",
        "suggest_canon",
        "studio_write",
        "research_and_jobs",
        "manage_projects",
        "commit_canon",
    }

    # Read key refused on studio_write, manage_projects, commit_canon
    assert (
        _call(auth_client, read_key, "save_scene_text", {"scene_id": scene_id, "content": "hi"})[
            "isError"
        ]
        is True
    )
    assert (
        _call(auth_client, read_key, "compile_manuscript", {"format": "markdown"})["isError"]
        is True
    )
    assert (
        _call(auth_client, read_key, "commit_proposal", {"proposal_id": "mut_1"})["isError"] is True
    )

    # Studio key writes scene text, beat sheet, character voice, sample, comment, ripple note
    saved = _call(
        auth_client,
        studio_key,
        "save_scene_text",
        {
            "scene_id": scene_id,
            "content": 'Ines whispered, "Watch the tide [TK: confirm bell time]."',
        },
    )
    assert saved["isError"] is False, saved
    assert saved["structuredContent"]["version_id"]

    beat = _call(
        auth_client,
        studio_key,
        "upsert_beat_sheet",
        {
            "scene_id": scene_id,
            "opening_bridge": "Cold mist lifts off the stones.",
            "beats": [{"id": "b1", "summary": "Ines checks the mooring chain."}],
        },
    )
    assert beat["isError"] is False, beat

    voice = _call(
        auth_client,
        studio_key,
        "upsert_character_voice",
        {
            "entity_id": names["Ines Varga"],
            "speech_rules": {"cadence": "clipped and brisk", "vocabulary": "nautical"},
        },
    )
    assert voice["isError"] is False, voice

    comment = _call(
        auth_client,
        studio_key,
        "add_inline_comment",
        {
            "target_kind": "scene",
            "target_id": scene_id,
            "body": "Echo the bell chime in scene 2.",
            "comment_kind": "ripple",
        },
    )
    assert comment["isError"] is False, comment
    inbox = _call(auth_client, read_key, "get_revision_inbox")["structuredContent"]
    assert inbox["counts"]["tk_markers"] >= 1
    assert inbox["counts"]["ripple_notes"] >= 1

    # Studio key still refused on manage_projects & commit_canon
    assert (
        _call(auth_client, studio_key, "compile_manuscript", {"format": "markdown"})["isError"]
        is True
    )
    assert (
        _call(auth_client, studio_key, "commit_proposal", {"proposal_id": "mut_1"})["isError"]
        is True
    )

    # Manage projects key compiles manuscript & forks What-If
    compiled = _call(
        auth_client,
        manage_key,
        "compile_manuscript",
        {"format": "markdown", "tk_mode": "strip"},
    )
    assert compiled["isError"] is False, compiled
    assert "Watch the tide" in compiled["structuredContent"]["content"]
    assert "[TK:" not in compiled["structuredContent"]["content"]

    what_if = _call(auth_client, manage_key, "create_what_if", {"name": "High Tide Variant"})
    assert what_if["isError"] is False, what_if

    # 3. Owner commit_canon workflow: suggest -> review_proposal -> commit_proposal -> journal provenance -> revert_commit!
    suggested = _call(
        auth_client,
        commit_key,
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
            "note": "Introduce harbormaster Clara Reed",
        },
    )
    assert suggested["isError"] is False, suggested
    proposal_id = suggested["structuredContent"]["proposal_id"]

    # Invalid verdicts and unknown operations must leave earlier decisions untouched.
    for invalid in ({"ordinal": 1}, {"ordinal": 9, "decision": "accepted"}):
        refused = _call(
            auth_client,
            commit_key,
            "review_proposal",
            {
                "proposal_id": proposal_id,
                "operation_decisions": [{"ordinal": 0, "decision": "rejected"}, invalid],
            },
        )
        assert refused["isError"] is True
        detail = auth_client.get(f"{base}/mutations/{proposal_id}").json()
        assert detail["operations"][0]["decision"] is None

    reviewed = _call(
        auth_client,
        commit_key,
        "review_proposal",
        {
            "proposal_id": proposal_id,
            "decision": "approve",
            "note": "Verified against outline",
            "operation_decisions": [{"ordinal": 0, "decision": "accepted"}],
        },
    )
    assert reviewed["isError"] is False, reviewed
    assert reviewed["structuredContent"]["machine_approved"] is True
    assert reviewed["structuredContent"]["approved_by_key_id"] == commit_meta["id"]

    committed = _call(auth_client, commit_key, "commit_proposal", {"proposal_id": proposal_id})
    assert committed["isError"] is False, committed
    rev_after = committed["structuredContent"]["revision"]

    # Check journal provenance directly through HTTP API
    mut_detail = auth_client.get(f"{base}/mutations/{proposal_id}").json()
    assert mut_detail["status"] == "committed"
    assert any(
        d["decision"] == "approved"
        and d["machine_approved"] is True
        and d["approved_by_key_id"] == commit_meta["id"]
        for d in mut_detail["decisions"]
    )
    assert any(
        e["name"] == "Clara Reed" for e in auth_client.get(f"{base}/entities").json()["items"]
    )

    # Revert the committed revision via revert_commit (100% journaled + machine_approved!)
    reverted = _call(
        auth_client,
        commit_key,
        "revert_commit",
        {"from_revision": rev_after - 1, "to_revision": rev_after, "note": "Roll back Clara Reed"},
    )
    assert reverted["isError"] is False, reverted
    assert reverted["structuredContent"]["machine_approved"] is True
    assert reverted["structuredContent"]["approved_by_key_id"] == commit_meta["id"]
    # Clara Reed is retired after revert!
    active_names = {
        e["name"]
        for e in auth_client.get(f"{base}/entities").json()["items"]
        if e["lifecycle"] == "active"
    }
    assert "Clara Reed" not in active_names

    # 4. Hard guardrail: ZERO workspace/member/credential/access-key admin or raw binary upload tools exist!
    all_tools = _rpc(auth_client, commit_key, "tools/list").json()["result"]["tools"]
    tool_names = {t["name"] for t in all_tools}
    assert len(tool_names) >= 50
    for forbidden in (
        "delete_workspace",
        "invite_member",
        "remove_member",
        "set_role",
        "transfer_ownership",
        "credential",
        "api_key",
        "access_key",
        "content_safety",
        "upload_lora",
        "upload_archive",
    ):
        assert not any(forbidden in name for name in tool_names), (
            f"Forbidden admin tool exposed: {forbidden}"
        )


def test_hosted_non_owner_cannot_mint_commit_canon_and_live_demotion_revokes_privilege(
    hosted_client, hosted_container
) -> None:
    from backend.domain.identity import IdentityClaims
    from tests.contract.test_workspace_scope import (
        _create_project,
        _create_workspace,
        _hosted_login,
    )

    def _login_as(sub: str, email: str, name: str) -> str:
        hosted_client.cookies.clear()
        hosted_container.identity_provider._claims = IdentityClaims(
            issuer=hosted_container.identity_provider.issuer,
            subject=sub,
            email=email,
            display_name=name,
        )
        return _hosted_login(hosted_client, hosted_container)

    owner_csrf = _login_as("owner-sub", "owner@ex.test", "Owner")
    ws = _create_workspace(hosted_client, owner_csrf, "studio-ws")
    prj = _create_project(hosted_client, owner_csrf, ws, "my-novel")
    owner_headers = {"X-CSRF-Token": owner_csrf, "X-Workspace-Id": ws}

    # Owner mints a commit_canon key
    made = hosted_client.post(
        "/api/v1/access-keys",
        json={
            "name": "Owner key",
            "project_id": prj,
            "scopes": ["commit_canon"],
            "expires_in_days": 14,
        },
        headers=owner_headers,
    )
    assert made.status_code == 201, made.text
    owner_key = made.json()["key"]
    assert "commit_proposal" in {
        t["name"] for t in _rpc(hosted_client, owner_key, "tools/list").json()["result"]["tools"]
    }

    # Invite an editor; editor MUST NOT be able to mint a commit_canon key (403)
    inv = hosted_client.post(
        f"/api/v1/workspaces/{ws}/invitations",
        json={"role": "editor", "email": "editor@ex.test"},
        headers=owner_headers,
    )
    assert inv.status_code == 201, inv.text
    token = inv.json()["token"]

    editor_csrf = _login_as("editor-sub", "editor@ex.test", "Editor")
    acc = hosted_client.post(
        "/api/v1/invitations/accept",
        json={"token": token},
        headers={"X-CSRF-Token": editor_csrf},
    )
    assert acc.status_code == 200, acc.text
    editor_headers = {"X-CSRF-Token": editor_csrf, "X-Workspace-Id": ws}

    refused_commit = hosted_client.post(
        "/api/v1/access-keys",
        json={"name": "Editor commit attempt", "scopes": ["commit_canon"], "expires_in_days": 7},
        headers=editor_headers,
    )
    assert refused_commit.status_code == 403

    # Live role demotion: if the owner is demoted to editor in tenancy store, commit_canon immediately vanishes!
    owner_key_pair, owner_membership = next(
        (pair, m)
        for pair, m in hosted_container.tenancy.memberships.items()
        if m.workspace_id == ws and m.role is Role.OWNER
    )
    hosted_container.tenancy.memberships[owner_key_pair] = owner_membership.model_copy(
        update={"role": Role.EDITOR}
    )
    demoted_tools = {
        t["name"] for t in _rpc(hosted_client, owner_key, "tools/list").json()["result"]["tools"]
    }
    assert "commit_proposal" not in demoted_tools
    refused_call = _call(hosted_client, owner_key, "commit_proposal", {"proposal_id": "mut_x"})
    assert refused_call["isError"] is True


def test_mcp_resources_pov_filtering_and_prompts(auth_client, fake_container) -> None:
    names = _sample_story(auth_client, fake_container)
    project_id = _project(fake_container)
    base = f"/api/v1/projects/{project_id}"

    # Create a character with secret aliases & attributes and a secret fact
    made = auth_client.post(
        f"{base}/entities",
        json={
            "type": "Character",
            "name": "Mr. Hollis",
            "aliases": ["The Night Thief"],
            "attributes": {"secret": "stole the ledger"},
            "expected_revision": 1,
        },
    )
    assert made.status_code == 201
    scene = auth_client.post(
        f"{base}/plan", json={"kind": "scene", "title": "Opening", "expected_revision": 2}
    ).json()
    auth_client.put(
        f"{base}/plan/{scene['id']}/studio/text",
        json={"content": "Fog drifted past the stone lamps [TK: name the street]."},
    )

    key, _ = _make_key(auth_client, name="Reader", scopes=["read_only"])

    # resources/list & resources/templates/list
    listed = _rpc(auth_client, key, "resources/list").json()["result"]["resources"]
    uris = {r["uri"] for r in listed}
    assert "novel://stories" in uris
    assert f"novel://stories/{project_id}/bible" in uris
    assert f"novel://stories/{project_id}/manuscript" in uris
    assert f"novel://stories/{project_id}/revision-inbox" in uris

    templates = _rpc(auth_client, key, "resources/templates/list").json()["result"][
        "resourceTemplates"
    ]
    assert any("{dossier_id}" in t["uriTemplate"] for t in templates)

    # Read POV-filtered bible resource -> MUST NOT leak "Night Thief" or "stole the ledger"!
    pov_bible = _rpc(
        auth_client,
        key,
        "resources/read",
        {"uri": f"novel://stories/{project_id}/bible?as_known_by={names['Captain Rooke']}"},
    ).json()["result"]["contents"][0]["text"]
    assert "Mr. Hollis" in pov_bible
    assert "Night Thief" not in pov_bible
    assert "stole the ledger" not in pov_bible

    # Read manuscript & revision-inbox resources
    manuscript = _rpc(
        auth_client, key, "resources/read", {"uri": f"novel://stories/{project_id}/manuscript"}
    ).json()["result"]["contents"][0]["text"]
    assert "Fog drifted past the stone lamps" in manuscript

    inbox = json.loads(
        _rpc(
            auth_client,
            key,
            "resources/read",
            {"uri": f"novel://stories/{project_id}/revision-inbox"},
        ).json()["result"]["contents"][0]["text"]
    )
    assert inbox["counts"]["tk_markers"] == 1

    # prompts/list & prompts/get
    prompts = _rpc(auth_client, key, "prompts/list").json()["result"]["prompts"]
    pnames = {p["name"] for p in prompts}
    assert pnames == {"bootstrap-parallel-world", "draft-scene-with-voices", "revise-chapter-pass"}

    rendered = _rpc(
        auth_client,
        key,
        "prompts/get",
        {
            "name": "bootstrap-parallel-world",
            "arguments": {"anchor_place": "Exeter, Devon", "era_genre": "1840s gaslamp"},
        },
    ).json()["result"]
    assert "Exeter, Devon" in rendered["messages"][0]["content"]["text"]


@pytest.mark.asyncio
async def test_extended_authoring_tools_use_service_contracts_and_selected_branch(
    auth_client, fake_container
):
    from backend.services.character_voice_service import (
        AuditionCandidate,
        AuditionResult,
        DialoguePolishPatches,
    )
    from backend.services.studio_service import BeatPlan
    from tests.contract.test_context_layers import _scene
    from tests.contract.test_god_hand import _world

    world = _world(auth_client, fake_container)
    scene = _scene(auth_client, world, "Quayside")["id"]
    key, _ = _make_key(
        auth_client,
        scopes=["read_only", "studio_write", "research_and_jobs", "manage_projects"],
        expires_in_days=60,
    )

    def call(name, /, **kwargs):
        result = _call(auth_client, key, name, kwargs)
        assert not result["isError"], (name, result)
        return result["structuredContent"]

    saved = call("save_scene_text", scene_id=scene, content='Mara said, "Find the harbor bell."')
    plan = _rpc(
        auth_client,
        key,
        "resources/read",
        {"uri": f"novel://stories/{_project(fake_container)}/plan"},
    )
    data = json.loads(plan.json()["result"]["contents"][0]["text"])
    assert scene in {item["id"] for item in data["items"]}
    assert call("search_passages", query="bell")["hits"]
    assert call("get_pacing")["written_scenes"] == 1
    assert call("get_scene_context", scene_id=scene)["items"]
    assert "rules" in call("list_rules")
    assert "affected_records" in call("impact_preview", entity_id=world["mara"])
    assert "findings" in call("run_checks")
    call("add_inline_comment", target_kind="plan", target_id=scene, body="Check the tide.")
    assert call("list_comments", target_kind="plan", target_id=scene)["comments"]
    alt = call("create_what_if", name="A different bell")["branch_id"]
    assert call("list_what_ifs")["what_ifs"][0]["id"] == alt
    assert call("compare_what_if", branch_id=alt)["changes"] == 0
    call(
        "save_scene_text",
        scene_id=scene,
        content="The secret foghorn.",
        what_if=alt,
        base_version_id=saved["version_id"],
    )
    assert call("search_passages", query="foghorn", what_if=alt)["hits"]
    assert not call("search_passages", query="foghorn")["hits"]

    mara = world["mara"]
    call("upsert_character_voice", entity_id=mara, speech_rules={"cadence": "clipped"})
    assert call("get_character_voice", entity_id=mara)["speech_rules"]["cadence"] == "clipped"
    added = call("manage_voice_sample", entity_id=mara, action="add", line="Stay here.")
    assert call("manage_voice_sample", entity_id=mara, action="pin", sample_id=added["sample_id"])[
        "pinned"
    ]
    assert call(
        "manage_voice_sample", entity_id=mara, action="delete", sample_id=added["sample_id"]
    )["deleted"]
    assert call("harvest_voice_samples", entity_id=mara)["samples"]
    fake_container.ai.queue(
        AuditionResult(candidates=[AuditionCandidate(speaker="Mara", line="Hold fast.")])
    )
    assert (
        call("audition_character_voice", entity_id=mara, situation="A storm")["samples"][0]["line"]
        == "Hold fast."
    )
    fake_container.ai.queue(BeatPlan(beats=["Ring the bell."]))
    assert call("generate_beat_sheet", scene_id=scene)["beats"][0]["text"] == "Ring the bell."
    fake_container.ai.queue(DialoguePolishPatches(summary="Already clear.", patches=[]))
    assert call("polish_scene_voices", scene_id=scene)["result"]["summary"] == "Already clear."

    await fake_container.gpu_routing.save_site_setup(
        base_url="https://gpu.example.org", enabled=True, daily_image_quota=10, daily_lora_quota=2
    )
    queued = call("generate_visual_draft", target_id=mara, what_if=alt)
    assert call("list_jobs", what_if=alt)["jobs"][0]["id"] == queued["job_id"]
    assert queued["job_id"] not in {j["id"] for j in call("list_jobs")["jobs"]}
    assert _call(auth_client, key, "get_job_status", {"job_id": queued["job_id"]})["isError"]
    await fake_container.job_runner.run_pending()
    job = call("get_job_status", job_id=queued["job_id"], what_if=alt)["job"]
    assert job["result"]["draft_ids"] == [
        d["id"] for d in call("list_visuals_and_loras", what_if=alt)["drafts"]
    ]
    assert not call("list_visuals_and_loras")["drafts"]
