"""Contract tests for unified inline comments & targeted patches across all 4 surfaces (ADR-027)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from backend.domain.agent_harness import ToolCallRequest, ToolTurnResponse
from backend.domain.canon.plans import PlanKind
from backend.domain.identity import AccessScope, AuthMode
from backend.domain.operations import CreateEntityOp, CreatePlanItemOp
from backend.services.schema_service import publish_starter_schema

pytestmark = pytest.mark.contract


def _seed(container: Any) -> dict[str, str]:
    ws = container.settings.AUTH_LOCAL_WORKSPACE_ID
    prj = container.settings.AUTH_LOCAL_PROJECT_ID
    scope = AccessScope(
        actor_user_id="local-user",
        auth_mode=AuthMode.LOCAL,
        workspace_id=ws,
        project_id=prj,
    )

    async def _run() -> dict[str, str]:
        await publish_starter_schema(
            container.schema_versions,
            workspace_id=ws,
            project_id=prj,
            created_by_user_id=scope.actor_user_id,
        )
        branch = await container.journal.working_branch(workspace_id=ws, project_id=prj)
        head = await container.canon_repository.get_head(
            workspace_id=ws, project_id=prj, branch_id=branch.id
        )
        proposal = await container.mutation_service.propose(
            scope,
            workspace_id=ws,
            project_id=prj,
            operations=[
                CreateEntityOp(
                    id="tmp:mara",
                    type="Character",
                    name="Mara Voss",
                    attributes={"_tags": ["lead"], "description": "Quiet harbor scout."},
                ),
                CreatePlanItemOp(
                    id="tmp:sc1",
                    kind=PlanKind.SCENE,
                    title="Harbour watch",
                    summary="Mara waits on the foggy quay.",
                ),
            ],
            expected_head=head,
        )
        await container.mutation_service.commit(scope, proposal.id)
        entities = await container.canon_repository.list_entities(
            workspace_id=ws, project_id=prj, limit=20
        )
        outline = await container.plan_service.outline(scope, ws, prj)
        from backend.domain.sources import SourceKind

        src = await container.source_service.create_text(
            ws,
            prj,
            title="Field Notes",
            kind=SourceKind.PASTE,
            content="Old rope hung beside the gate.",
            actor_user_id=scope.actor_user_id,
        )
        await container.studio_service.save(
            scope,
            ws,
            prj,
            outline.items[0].id,
            content="The lamps were out on the quay.",
            base_version_id=None,
        )
        return {
            "ws": ws,
            "prj": prj,
            "entity": entities[0].id,
            "scene": outline.items[0].id,
            "source_text": src.id,
        }

    return asyncio.run(_run())


def _ask_and_accept(
    client: Any,
    container: Any,
    prj: str,
    target_kind: str,
    target_id: str,
    quote: str,
    replacement: str,
) -> dict[str, Any]:
    created = client.post(
        f"/api/v1/projects/{prj}/comments",
        json={
            "target_kind": target_kind,
            "target_id": target_id,
            "body": "Tighten this line.",
            "quote": quote,
        },
    )
    assert created.status_code == 201, created.text
    cid = created.json()["id"]

    container.ai.queue(
        ToolTurnResponse(
            tool_calls=(
                ToolCallRequest(
                    id="c1",
                    name="propose_prose_patch",
                    arguments={
                        "target_kind": target_kind,
                        "target_id": target_id,
                        "quote": quote,
                        "replacement": replacement,
                        "reason": "Sharper imagery",
                    },
                ),
            )
        )
    )
    container.ai.queue(ToolTurnResponse(text="Proposed a tighter line."))
    asked = client.post(f"/api/v1/projects/{prj}/comments/{cid}/ask", json={"mode": "patch"})
    assert asked.status_code == 200, asked.text
    patch = asked.json()["patch"]
    assert patch is not None and patch["status"] == "proposed"

    accepted = client.post(f"/api/v1/projects/{prj}/comments/patches/{patch['id']}/accept")
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "accepted"
    return accepted.json()


def test_inline_comments_and_patches_across_all_four_surfaces(
    auth_client: Any, fake_container: Any
) -> None:
    ids = _seed(fake_container)
    prj = ids["prj"]

    # 1. Scene -> creates a new immutable SourceVersion
    _ask_and_accept(
        auth_client,
        fake_container,
        prj,
        "scene",
        ids["scene"],
        "lamps were out",
        "lanterns hung dark",
    )
    studio_after = auth_client.get(f"/api/v1/projects/{prj}/plan/{ids['scene']}/studio").json()
    assert "lanterns hung dark" in studio_after["content"]
    assert len(studio_after["versions"]) == 2

    # 2. Source text -> creates a new immutable SourceVersion
    _ask_and_accept(
        auth_client,
        fake_container,
        prj,
        "source_text",
        ids["source_text"],
        "Old rope",
        "Salt-stiff hemp",
    )
    text_after = auth_client.get(f"/api/v1/projects/{prj}/texts/{ids['source_text']}").json()
    assert "Salt-stiff hemp" in text_after["content"]
    assert len(text_after["versions"]) == 2

    # 3. Plan item -> commits UpdatePlanItemOp updating summary
    _ask_and_accept(
        auth_client,
        fake_container,
        prj,
        "plan_item",
        ids["scene"],
        "foggy quay",
        "rain-slick quay",
    )
    plan_after = auth_client.get(f"/api/v1/projects/{prj}/plan").json()
    assert "rain-slick quay" in plan_after["items"][0]["summary"]

    # 4. Entity -> merges attributes so _tags is preserved alongside updated description
    _ask_and_accept(
        auth_client,
        fake_container,
        prj,
        "entity",
        ids["entity"],
        "Quiet harbor scout",
        "Watchful harbor scout",
    )
    ent_after = auth_client.get(f"/api/v1/projects/{prj}/entities/{ids['entity']}").json()
    assert "Watchful harbor scout" in ent_after["attributes"]["description"]
    assert ent_after["attributes"]["_tags"] == ["lead"]


def test_stale_anchor_returns_409(auth_client: Any, fake_container: Any) -> None:
    ids = _seed(fake_container)
    prj = ids["prj"]
    created = auth_client.post(
        f"/api/v1/projects/{prj}/comments",
        json={
            "target_kind": "scene",
            "target_id": ids["scene"],
            "body": "Trim this.",
            "quote": "lamps were out",
        },
    )
    cid = created.json()["id"]
    fake_container.ai.queue(
        ToolTurnResponse(
            tool_calls=(
                ToolCallRequest(
                    id="c1",
                    name="propose_prose_patch",
                    arguments={
                        "target_kind": "scene",
                        "target_id": ids["scene"],
                        "quote": "lamps were out",
                        "replacement": "lanterns died",
                    },
                ),
            )
        )
    )
    fake_container.ai.queue(ToolTurnResponse(text="Ready."))
    patch_id = auth_client.post(
        f"/api/v1/projects/{prj}/comments/{cid}/ask", json={"mode": "patch"}
    ).json()["patch"]["id"]

    # Concurrent edit replaces the entire scene text so the anchor can no longer relocate.
    cur_ver = auth_client.get(f"/api/v1/projects/{prj}/plan/{ids['scene']}/studio").json()[
        "version_id"
    ]
    saved = auth_client.put(
        f"/api/v1/projects/{prj}/plan/{ids['scene']}/studio/text",
        json={
            "content": "Completely different morning scene at the market.",
            "base_version_id": cur_ver,
        },
    )
    assert saved.status_code == 200, saved.text

    res = auth_client.post(f"/api/v1/projects/{prj}/comments/patches/{patch_id}/accept")
    assert res.status_code == 409, res.text
    assert res.json()["code"] == "stale_anchor"
