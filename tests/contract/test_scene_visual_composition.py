"""Contract tests for multi-LoRA scene composition, vision continuity checks, and inpaint (ADR-028)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from backend.domain.canon.plans import PlanRef
from backend.domain.identity import AccessScope, AuthMode
from backend.domain.operations import CreateEntityOp, CreatePlanItemOp
from backend.domain.visuals import LoraAdapter, LoraScopeKind, LoraStatus, ThemeId
from backend.services.schema_service import publish_starter_schema
from backend.services.visual_service import VisualCheckFinding, VisualCheckSheet

pytestmark = pytest.mark.contract


def _seed_scene(container: Any) -> tuple[str, str, dict[str, str]]:
    ws = container.settings.AUTH_LOCAL_WORKSPACE_ID
    prj = container.settings.AUTH_LOCAL_PROJECT_ID
    scope = AccessScope(
        actor_user_id="local-user",
        auth_mode=AuthMode.LOCAL,
        workspace_id=ws,
        project_id=prj,
    )

    async def _run() -> tuple[str, str, dict[str, str]]:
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
                CreateEntityOp(id="tmp:aria", type="Character", name="Aria"),
                CreateEntityOp(id="tmp:tobin", type="Character", name="Tobin"),
                CreateEntityOp(id="tmp:mara", type="Character", name="Mara"),
                CreateEntityOp(id="tmp:quay", type="Location", name="Lantern Quay"),
                CreateEntityOp(id="tmp:key", type="Object", name="Brass Key"),
            ],
            expected_head=head,
        )
        await container.mutation_service.commit(scope, prop.id)
        ents = await container.canon_repository.list_entities(
            workspace_id=ws, project_id=prj, limit=20
        )
        by_name = {e.name: e.id for e in ents}
        head2 = await container.canon_repository.get_head(
            workspace_id=ws, project_id=prj, branch_id=branch.id
        )
        plan_prop = await container.mutation_service.propose(
            scope,
            workspace_id=ws,
            project_id=prj,
            operations=[
                CreatePlanItemOp(
                    id="tmp:scene",
                    kind="scene",
                    title="Meeting at the Quay",
                    summary="Aria, Tobin, and Mara trade the brass key under rain.",
                    refs=[
                        PlanRef(entity_id=by_name["Aria"], role="participant"),
                        PlanRef(entity_id=by_name["Tobin"], role="participant"),
                        PlanRef(entity_id=by_name["Mara"], role="participant"),
                        PlanRef(entity_id=by_name["Lantern Quay"], role="place"),
                        PlanRef(entity_id=by_name["Brass Key"], role="participant"),
                    ],
                )
            ],
            expected_head=head2,
        )
        await container.mutation_service.commit(scope, plan_prop.id)
        items = await container.canon_repository.list_plan_items(
            workspace_id=ws, project_id=prj, limit=10
        )
        by_name["scene"] = items[0].id

        # Register active LoRAs for 2 characters and the location.
        for label, eid, kind, trigger in (
            ("Aria LoRA", by_name["Aria"], LoraScopeKind.CHARACTER, "ne_aria_01"),
            ("Tobin LoRA", by_name["Tobin"], LoraScopeKind.CHARACTER, "ne_tobin_01"),
            ("Mara LoRA", by_name["Mara"], LoraScopeKind.CHARACTER, "ne_mara_01"),
            ("Quay LoRA", by_name["Lantern Quay"], LoraScopeKind.LOCATION, "ne_quay_01"),
        ):
            await container.gpu_store.save_adapter(
                LoraAdapter(
                    workspace_id=ws,
                    project_id=prj,
                    id=f"lra_{trigger}",
                    dataset_id=f"lds_{trigger}",
                    entity_id=eid,
                    scope_kind=kind,
                    name=label,
                    trigger_word=trigger,
                    theme_id=ThemeId.ANIME_MANGA,
                    base_checkpoint="illustrious-xl-v1",
                    status=LoraStatus.ACTIVE,
                )
            )
        return ws, prj, by_name

    return asyncio.run(_run())


def test_scene_compose_slots_vision_check_and_inpaint(
    auth_client: Any, fake_container: Any
) -> None:
    _ws, prj, ids = _seed_scene(fake_container)
    asyncio.run(
        fake_container.gpu_routing.save_site_setup(
            base_url="https://gpu.example.org",
            enabled=True,
            daily_image_quota=10,
            daily_lora_quota=2,
        )
    )
    auth_client.put(f"/api/v1/projects/{prj}/visual-style", json={"theme_id": "anime-manga"})

    preview_resp = auth_client.post(
        f"/api/v1/projects/{prj}/visual-context/preview",
        json={"target_kind": "scene", "target_id": ids["scene"], "task": "scene_compose"},
    )
    assert preview_resp.status_code == 200, preview_resp.text
    slots = {s["slot"]: s for s in preview_resp.json()["composition_slots"]}
    assert slots["left"]["conditioning_mode"] == "lora"
    assert slots["right"]["conditioning_mode"] == "lora"
    assert slots["reference_3"]["conditioning_mode"] == "reference"
    assert slots["reference_3"]["lora_id"] is None
    assert slots["background"]["conditioning_mode"] == "lora"
    assert slots["background"]["entity_id"] == ids["Lantern Quay"]
    prop_slots = [s for name, s in slots.items() if name.startswith("prop_")]
    assert len(prop_slots) == 1
    assert prop_slots[0]["conditioning_mode"] == "reference"
    assert prop_slots[0]["entity_id"] == ids["Brass Key"]

    gen_resp = auth_client.post(
        f"/api/v1/projects/{prj}/visual-drafts",
        json={"target_kind": "scene", "target_id": ids["scene"], "task": "scene_compose"},
    )
    assert gen_resp.status_code == 202, gen_resp.text
    ran = asyncio.run(fake_container.job_runner.run_pending())
    assert len(ran) == 1
    draft_id = ran[0].result["draft_ids"][0]

    img = auth_client.get(f"/api/v1/projects/{prj}/visual-drafts/{draft_id}/image")
    assert img.status_code == 200
    assert b"tEXt" not in img.content

    # Text-only route must refuse with 409 cannot_see_pictures.
    fake_container.ai.sees_images = False
    refused = auth_client.post(f"/api/v1/projects/{prj}/visual-drafts/{draft_id}/check")
    assert refused.status_code == 409, refused.text
    assert refused.json()["code"] == "cannot_see_pictures"

    # Vision-capable route inspects picture 1 and persists findings.
    fake_container.ai.sees_images = True
    fake_container.ai.queue(
        VisualCheckSheet(
            findings=[
                VisualCheckFinding(
                    claim="Missing cloak clasp",
                    severity="warn",
                    evidence="Shoulder bare",
                    region=[0.2, 0.2, 0.3, 0.3],
                )
            ]
        )
    )
    checked = auth_client.post(f"/api/v1/projects/{prj}/visual-drafts/{draft_id}/check")
    assert checked.status_code == 200, checked.text
    assert checked.json()["findings"][0]["claim"] == "Missing cloak clasp"

    listed = auth_client.get(
        f"/api/v1/projects/{prj}/visual-drafts",
        params={"target_kind": "scene", "target_id": ids["scene"]},
    ).json()["items"]
    assert listed[0]["manifest"]["check_findings"][0]["claim"] == "Missing cloak clasp"

    fake_container.ai.queue(VisualCheckSheet(findings=[]))
    assert (
        auth_client.post(f"/api/v1/projects/{prj}/visual-drafts/{draft_id}/check").status_code
        == 200
    )
    keys = [record.idempotency_key for record in fake_container.usage.records]
    assert len(set(keys)) == 2

    # Out-of-bounds region is rejected with 400 validation_error.
    bad_region = auth_client.post(
        f"/api/v1/projects/{prj}/visual-drafts/{draft_id}/inpaint",
        json={"region": [0.8, 0.8, 0.5, 0.5], "extra_prompt": "Add brass clasp"},
    )
    assert bad_region.status_code == 400, bad_region.text
    assert bad_region.json()["code"] == "validation_error"

    # Valid region queues a new metadata-stripped inpaint draft.
    inpaint_resp = auth_client.post(
        f"/api/v1/projects/{prj}/visual-drafts/{draft_id}/inpaint",
        json={"region": [0.2, 0.2, 0.3, 0.3], "extra_prompt": "Add brass clasp"},
    )
    assert inpaint_resp.status_code == 202, inpaint_resp.text
    ran2 = asyncio.run(fake_container.job_runner.run_pending())
    assert len(ran2) == 1
    inpaint_id = ran2[0].result["draft_ids"][0]
    assert inpaint_id != draft_id
    inpaint_img = auth_client.get(f"/api/v1/projects/{prj}/visual-drafts/{inpaint_id}/image")
    assert inpaint_img.status_code == 200
    assert b"tEXt" not in inpaint_img.content
    drafts_after = auth_client.get(
        f"/api/v1/projects/{prj}/visual-drafts",
        params={"target_kind": "scene", "target_id": ids["scene"]},
    ).json()["items"]
    by_id = {d["id"]: d for d in drafts_after}
    assert by_id[inpaint_id]["task"] == "inpaint"
