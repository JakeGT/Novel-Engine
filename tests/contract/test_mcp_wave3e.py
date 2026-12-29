"""Contract & security tests for Full Remote-Control Stateful SSE MCP (ADR-033, MCP-001)."""

from __future__ import annotations

import json

import pytest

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
            "beats": [{"id": "b1", "text": "Ines checks the mooring chain."}],
        },
    )
    assert beat["isError"] is False, beat
    assert beat["structuredContent"]["beats"] == 1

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

    reviewed = _call(
        auth_client,
        commit_key,
        "review_proposal",
        {"proposal_id": proposal_id, "decision": "approve", "note": "Verified against outline"},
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

    # Create a known character with secret aliases & attributes, plus an unmet secret character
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
    hollis_id = made.json()["id"]
    unmet = auth_client.post(
        f"{base}/entities",
        json={
            "type": "Character",
            "name": "The Whisperer",
            "aliases": ["Hidden Broker"],
            "expected_revision": 2,
        },
    )
    assert unmet.status_code == 201
    belief = auth_client.post(
        f"{base}/beliefs",
        json={
            "holder_entity_id": names["Captain Rooke"],
            "proposition": {
                "subject_id": hollis_id,
                "predicate": "KNOWS",
                "object": {
                    "kind": "entity_ref",
                    "entity_id": names["Ines Varga"],
                    "project_id": project_id,
                },
            },
            "source_ref": "author",
            "expected_revision": 3,
        },
    )
    assert belief.status_code == 201, belief.text
    scene = auth_client.post(
        f"{base}/plan", json={"kind": "scene", "title": "Opening", "expected_revision": 4}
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

    # Read POV-filtered bible resource -> MUST include Mr. Hollis, MUST NOT leak secrets or unmet characters!
    pov_bible = _rpc(
        auth_client,
        key,
        "resources/read",
        {"uri": f"novel://stories/{project_id}/bible?as_known_by={names['Captain Rooke']}"},
    ).json()["result"]["contents"][0]["text"]
    assert "Mr. Hollis" in pov_bible
    assert "Night Thief" not in pov_bible
    assert "stole the ledger" not in pov_bible
    assert "The Whisperer" not in pov_bible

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
