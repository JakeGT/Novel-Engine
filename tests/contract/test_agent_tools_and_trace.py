"""Contract tests for shared AgentToolRegistry, POV parity with MCP, and /agent-runs trace API."""

from __future__ import annotations

from typing import Any

import pytest

from backend.domain.agent_harness import ToolCallRequest, ToolTurnResponse
from backend.domain.canon.assertions import FactVisibility
from backend.domain.canon.plans import PlanKind
from backend.domain.canon.propositions import Proposition, StringObject
from backend.domain.identity import AccessScope, AuthMode
from backend.domain.operations import (
    AssertFactOp,
    CreateEntityOp,
    CreatePlanItemOp,
)
from backend.services.agent_tools import AgentToolContext

pytestmark = pytest.mark.contract


def _seed_story(container: Any) -> dict[str, str]:
    import asyncio

    scope = AccessScope(
        actor_user_id="local-user",
        auth_mode=AuthMode.LOCAL,
        workspace_id=container.settings.AUTH_LOCAL_WORKSPACE_ID,
        project_id=container.settings.AUTH_LOCAL_PROJECT_ID,
    )

    async def _run() -> dict[str, str]:
        from backend.services.schema_service import publish_starter_schema

        ws = scope.workspace_id or ""
        prj = scope.project_id or ""
        await publish_starter_schema(
            container.schema_versions,
            workspace_id=ws,
            project_id=prj,
            created_by_user_id=scope.actor_user_id,
        )
        ms = container.mutation_service
        repo = container.canon_repository
        journal = container.journal
        branch = await journal.working_branch(workspace_id=ws, project_id=prj)
        head = await repo.get_head(workspace_id=ws, project_id=prj, branch_id=branch.id)
        proposal = await ms.propose(
            scope,
            workspace_id=ws,
            project_id=prj,
            operations=[
                CreateEntityOp(id="tmp:mara", type="Character", name="Mara Voss"),
                CreateEntityOp(id="tmp:tobin", type="Character", name="Tobin"),
                AssertFactOp(
                    id="tmp:fct1",
                    proposition=Proposition(
                        subject_id="tmp:tobin",
                        predicate="HAS_NAME",
                        object=StringObject(value="secret informer"),
                    ),
                    visibility=FactVisibility.SECRET,
                ),
                CreatePlanItemOp(id="tmp:sc1", kind=PlanKind.SCENE, title="Harbour watch"),
            ],
            expected_head=head,
        )
        committed = await ms.commit(scope, proposal.id)
        assert committed.revision == 1
        entities = await repo.list_entities(workspace_id=ws, project_id=prj, limit=50)
        by_name = {e.name: e.id for e in entities}
        outline = await container.plan_service.outline(scope, ws, prj)
        return {
            "mara": by_name["Mara Voss"],
            "tobin": by_name["Tobin"],
            "scene": outline.items[0].id,
            "ws": ws,
            "prj": prj,
        }

    return asyncio.run(_run())


def test_internal_read_entry_matches_mcp_pov_secret_isolation(fake_container: Any) -> None:
    import asyncio

    ids = _seed_story(fake_container)
    scope = AccessScope(
        actor_user_id="local-user",
        auth_mode=AuthMode.LOCAL,
        workspace_id=ids["ws"],
        project_id=ids["prj"],
    )
    ctx = AgentToolContext(container=fake_container, scope=scope)
    author_res = asyncio.run(
        fake_container.agent_tools.call(
            ctx,
            ToolCallRequest(id="1", name="read_entry", arguments={"entry_id": ids["tobin"]}),
        )
    )
    assert author_res.ok is True
    assert "secret informer" in author_res.summary

    pov_res = asyncio.run(
        fake_container.agent_tools.call(
            ctx,
            ToolCallRequest(
                id="2",
                name="read_entry",
                arguments={"entry_id": ids["tobin"], "as_known_by": ids["mara"]},
            ),
        )
    )
    assert pov_res.ok is True
    assert "secret informer" not in pov_res.summary


def test_verify_and_repair_draft_exposes_redacted_agent_trace(
    auth_client: Any, fake_container: Any
) -> None:
    import asyncio

    ids = _seed_story(fake_container)
    estimate = auth_client.post(
        f"/api/v1/projects/{ids['prj']}/plan/{ids['scene']}/studio/estimate",
        json={"verify_and_repair": True, "beat_plan": True},
    ).json()
    assert estimate["sending"]["role"] == "agent"
    assert estimate["sending"]["pictures"] == []
    assert estimate["beat_plan_sending"]["role"] == "check"
    assert estimate["beat_plan_sending"]["pictures"] == []
    fake_container.ai.queue(ToolTurnResponse(text="Too short."))
    fake_container.ai.queue(
        ToolTurnResponse(
            text="Mara watched the dark harbour wall carefully while the cold tide turned beside the quay."
        )
    )
    resp = auth_client.post(
        f"/api/v1/projects/{ids['prj']}/plan/{ids['scene']}/studio/drafts",
        json={
            "variants": 1,
            "words": 150,
            "direction": "Cold night.",
            "verify_and_repair": True,
        },
    )
    assert resp.status_code == 202, resp.text
    job_id = resp.json()["id"]

    done = asyncio.run(fake_container.job_runner.run_pending())
    assert [job.status.value for job in done] == ["succeeded"], done

    runs_resp = auth_client.get(
        f"/api/v1/projects/{ids['prj']}/agent-runs", params={"job_id": job_id}
    )
    assert runs_resp.status_code == 200
    items = runs_resp.json()["items"]
    assert len(items) == 1
    run_id = items[0]["id"]
    assert items[0]["mode"] == "verify_repair"
    assert items[0]["status"] == "succeeded"

    detail = auth_client.get(f"/api/v1/projects/{ids['prj']}/agent-runs/{run_id}")
    assert detail.status_code == 200
    events = detail.json()["events"]
    assert len(events) >= 2
    assert all("dark harbour wall" not in e["label"] for e in events)
