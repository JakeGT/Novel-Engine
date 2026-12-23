"""Contract tests for the two-gate LoRA training pipeline and auto-selection in visual_context (ADR-028)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from backend.domain.identity import AccessScope, AuthMode
from backend.domain.operations import CreateEntityOp
from backend.services.lora_service import LoraCaptionSheet
from backend.services.schema_service import publish_starter_schema

pytestmark = pytest.mark.contract


def _seed_aria(container: Any) -> tuple[str, str, str]:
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
            operations=[CreateEntityOp(id="tmp:aria", type="Character", name="Aria")],
            expected_head=head,
        )
        await container.mutation_service.commit(scope, prop.id)
        ents = await container.canon_repository.list_entities(
            workspace_id=ws, project_id=prj, limit=10
        )
        return ws, prj, ents[0].id

    return asyncio.run(_run())


def test_lora_two_gate_workflow_and_story_time_auto_selection(
    auth_client: Any, fake_container: Any
) -> None:
    _ws, prj, entity_id = _seed_aria(fake_container)
    asyncio.run(
        fake_container.gpu_routing.save_site_setup(
            base_url="https://gpu.example.org",
            enabled=True,
            daily_image_quota=10,
            daily_lora_quota=2,
        )
    )
    auth_client.put(f"/api/v1/projects/{prj}/visual-style", json={"theme_id": "anime-manga"})

    ds_resp = auth_client.post(
        f"/api/v1/projects/{prj}/lora-datasets",
        json={
            "entity_id": entity_id,
            "scope_kind": "character",
            "name": "Aria",
            "items": [{"asset_id": "ast_1", "version_id": "ver_1", "caption": ""}],
        },
    )
    assert ds_resp.status_code == 201, ds_resp.text
    ds = ds_resp.json()
    ds_id = ds["id"]
    trigger = ds["trigger_word"]

    # Training MUST be refused before Author Gate 1 locks the dataset.
    refused = auth_client.post(
        f"/api/v1/projects/{prj}/loras/train",
        json={"dataset_id": ds_id, "name": "Scarred Aria"},
    )
    assert refused.status_code == 409, refused.text

    # Optional AI caption drafting injects trigger token.
    fake_container.ai.queue(
        LoraCaptionSheet(captions=[f"{trigger}, navy cloak, warm lantern light"])
    )
    captioned = auth_client.post(
        f"/api/v1/projects/{prj}/lora-datasets/{ds_id}/caption",
        json={"subject_name": "Aria"},
    )
    assert captioned.status_code == 200, captioned.text
    assert trigger in captioned.json()["items"][0]["caption"]

    # Each new generation is a separate provider call even for the same frame count.
    fake_container.ai.queue(LoraCaptionSheet(captions=[f"{trigger}, second caption"]))
    assert (
        auth_client.post(
            f"/api/v1/projects/{prj}/lora-datasets/{ds_id}/caption",
            json={"subject_name": "Aria", "notes": "Focus on clothing"},
        ).status_code
        == 200
    )
    keys = [record.idempotency_key for record in fake_container.usage.records]
    assert len(set(keys)) == 2

    # Gate 1: lock dataset.
    locked = auth_client.post(f"/api/v1/projects/{prj}/lora-datasets/{ds_id}/lock")
    assert locked.status_code == 200, locked.text
    assert locked.json()["locked_at"] is not None

    # Train job produces awaiting_review adapter + metadata-stripped 4-panel grid.
    train_resp = auth_client.post(
        f"/api/v1/projects/{prj}/loras/train",
        json={"dataset_id": ds_id, "name": "Scarred Aria", "steps": 200},
    )
    assert train_resp.status_code == 202, train_resp.text
    adapter_id = train_resp.json()["adapter"]["id"]
    ran = asyncio.run(fake_container.job_runner.run_pending())
    assert len(ran) == 1
    assert ran[0].result["status"] == "awaiting_review"

    grid = auth_client.get(f"/api/v1/projects/{prj}/loras/{adapter_id}/validation-grid")
    assert grid.status_code == 200
    assert b"tEXt" not in grid.content

    # Gate 2: activate with applies_from=10.
    act = auth_client.post(
        f"/api/v1/projects/{prj}/loras/{adapter_id}/activate",
        json={"applies_from": 10},
    )
    assert act.status_code == 200, act.text
    assert act.json()["status"] == "active"

    # Auto-selection respects story-time window.
    before = auth_client.post(
        f"/api/v1/projects/{prj}/visual-context/preview",
        json={"target_kind": "entity", "target_id": entity_id, "story_time": 5},
    ).json()
    assert before["loras_used"] == []
    assert trigger not in before["prompt"]

    after = auth_client.post(
        f"/api/v1/projects/{prj}/visual-context/preview",
        json={"target_kind": "entity", "target_id": entity_id, "story_time": 12},
    ).json()
    assert [a["id"] for a in after["loras_used"]] == [adapter_id]
    assert trigger in after["prompt"]


def test_training_retry_key_cannot_reuse_a_different_job(auth_client, fake_container):
    _, prj, entity_id = _seed_aria(fake_container)
    asyncio.run(
        fake_container.gpu_routing.save_site_setup(
            base_url="https://gpu.example.org",
            enabled=True,
            daily_image_quota=1,
            daily_lora_quota=1,
        )
    )
    base = f"/api/v1/projects/{prj}"
    dataset = auth_client.post(
        f"{base}/lora-datasets",
        json={
            "entity_id": entity_id,
            "scope_kind": "character",
            "name": "Aria",
            "items": [{"asset_id": "ast_1", "version_id": "ver_1", "caption": "Aria"}],
        },
    ).json()["id"]
    assert auth_client.post(f"{base}/lora-datasets/{dataset}/lock").status_code == 200
    url = f"{base}/loras/train"
    image = {"target_kind": "entity", "target_id": entity_id, "idempotency_key": "image"}
    assert auth_client.post(f"{base}/visual-drafts", json=image).status_code == 202
    request = {"dataset_id": dataset, "name": "Aria", "steps": 200, "idempotency_key": "train"}
    assert auth_client.post(url, json={**request, "idempotency_key": "image"}).status_code == 409
    first = auth_client.post(url, json=request)
    assert first.status_code == 202, first.text
    assert auth_client.post(url, json=request).json() == first.json()
    for edit in (
        {"dataset_id": "other"},
        {"steps": 300},
        {"default_strength": 0.7},
        {"name": "Other"},
    ):
        assert auth_client.post(url, json={**request, **edit}).status_code == 409
    assert (
        auth_client.post(
            f"{base}/visual-drafts", json={**image, "idempotency_key": "train"}
        ).status_code
        == 409
    )
    assert len(auth_client.get(f"{base}/loras").json()["items"]) == 1
