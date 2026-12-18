"""Contract tests for free bundle preview, parallel subagent audits, and falsifier pass (HAR-005/006)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from backend.domain.canon.plans import PlanKind
from backend.domain.identity import AccessScope, AuthMode
from backend.domain.operations import CreateEntityOp, CreatePlanItemOp
from backend.services.schema_service import publish_starter_schema
from backend.services.subagent_audit import (
    CandidateFinding,
    CandidateFindingSheet,
    FalsifierVerdict,
    FalsifierVerdictSheet,
)

pytestmark = pytest.mark.contract


def _seed_scene(container: Any) -> tuple[str, str, str]:
    ws = container.settings.AUTH_LOCAL_WORKSPACE_ID
    prj = container.settings.AUTH_LOCAL_PROJECT_ID
    scope = AccessScope(
        actor_user_id="local-user",
        auth_mode=AuthMode.LOCAL,
        workspace_id=ws,
        project_id=prj,
    )

    async def _run() -> tuple[str, str, str]:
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
        prop = await container.mutation_service.propose(
            scope,
            workspace_id=ws,
            project_id=prj,
            operations=[
                CreateEntityOp(id="tmp:mara", type="Character", name="Mara Voss"),
                CreatePlanItemOp(id="tmp:sc1", kind=PlanKind.SCENE, title="Harbour watch"),
            ],
            expected_head=head,
        )
        await container.mutation_service.commit(scope, prop.id)
        outline = await container.plan_service.outline(scope, ws, prj)
        scene_id = outline.items[0].id
        return ws, prj, scene_id

    return asyncio.run(_run())


def test_bundle_preview_is_free_and_falsifier_filters_false_positives(
    auth_client: Any, fake_container: Any
) -> None:
    _ws, prj, scene_id = _seed_scene(fake_container)
    saved = auth_client.put(
        f"/api/v1/projects/{prj}/plan/{scene_id}/studio/text",
        json={"content": "Mara stood on the cold quay holding a brass key."},
    )
    assert saved.status_code == 200, saved.text

    # Preview makes zero model calls.
    calls_before = len(fake_container.ai.calls)
    preview_resp = auth_client.post(
        f"/api/v1/projects/{prj}/audits/bundles/preview",
        json={"scene_ids": [scene_id], "dimensions": ["pov", "state"]},
    )
    assert preview_resp.status_code == 200, preview_resp.text
    plan = preview_resp.json()
    assert plan["coverage_complete"] is True
    assert len(plan["units"]) == 2
    assert len(fake_container.ai.calls) == calls_before

    # Subagent 1 reports a supported finding; subagent 2 reports a planted false positive.
    fake_container.ai.queue(
        CandidateFindingSheet(
            findings=[
                CandidateFinding(
                    scene_id=scene_id,
                    quote="cold quay",
                    claim="Mara mentions the quay without knowing the harbour curfew.",
                    severity="warn",
                    evidence="Curfew rule applies to Harbour.",
                )
            ]
        )
    )
    fake_container.ai.queue(
        CandidateFindingSheet(
            findings=[
                CandidateFinding(
                    scene_id=scene_id,
                    quote="brass key",
                    claim="The key is said to be wooden.",
                    severity="high",
                    evidence="Hallucinated mismatch.",
                )
            ]
        )
    )
    # Falsifier keeps index 0 and refutes index 1.
    fake_container.ai.queue(
        FalsifierVerdictSheet(
            verdicts=[
                FalsifierVerdict(
                    finding_index=0, refuted=False, reason="Consistent with curfew rule."
                ),
                FalsifierVerdict(
                    finding_index=1,
                    refuted=True,
                    reason="The scene explicitly says brass key, not wooden.",
                ),
            ]
        )
    )

    start_resp = auth_client.post(
        f"/api/v1/projects/{prj}/audits/subagents",
        json={
            "scene_ids": [scene_id],
            "dimensions": ["pov", "state"],
            "post_inline_comments": True,
        },
    )
    assert start_resp.status_code == 202, start_resp.text
    job_id = start_resp.json()["job_id"]

    ran = asyncio.run(fake_container.job_runner.run_pending())
    assert len(ran) == 1
    assert ran[0].id == job_id
    assert ran[0].result["candidates_total"] == 2
    assert ran[0].result["refuted_count"] == 1
    assert ran[0].result["surviving_count"] == 1
    assert ran[0].result["posted_comments"] == 1

    # Surviving finding appears in unified inline comments sidebar; refuted one does not.
    comments = auth_client.get(
        f"/api/v1/projects/{prj}/comments",
        params={"target_kind": "scene", "target_id": scene_id, "include_findings": "false"},
    )
    assert comments.status_code == 200, comments.text
    bodies = [item["comment"]["body"] for item in comments.json()["items"]]
    assert len(bodies) == 1
    assert "curfew" in bodies[0]
    assert "wooden" not in bodies[0]
