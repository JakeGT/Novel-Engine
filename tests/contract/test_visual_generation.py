"""Contract tests for visual drafts, PNG tEXt metadata stripping, and Keep boundary (ADR-028)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from backend.adapters.image_processor import ProcessorLimits, SubprocessImageProcessor
from backend.domain.canon.assertions import FactVisibility
from backend.domain.canon.propositions import Proposition, StringObject
from backend.domain.identity import AccessScope, AuthMode
from backend.domain.operations import AssertFactOp, CreateEntityOp
from backend.services.schema_service import publish_starter_schema
from tests.gpu_doubles import FAKE_PNG_TEXT_VALUE, make_synthetic_png_with_metadata

pytestmark = pytest.mark.contract


def _seed_character(container: Any) -> tuple[str, str, str]:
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
                CreateEntityOp(id="tmp:aria", type="Character", name="Aria"),
                AssertFactOp(
                    id="tmp:sec",
                    proposition=Proposition(
                        subject_id="tmp:aria",
                        predicate="HAS_NAME",
                        object=StringObject(value="secret heir tattoo"),
                    ),
                    visibility=FactVisibility.SECRET,
                ),
            ],
            expected_head=head,
        )
        await container.mutation_service.commit(scope, prop.id)
        ents = await container.canon_repository.list_entities(
            workspace_id=ws, project_id=prj, limit=10
        )
        return ws, prj, ents[0].id

    return asyncio.run(_run())


def test_visual_draft_strips_png_text_metadata_and_keeps_to_media_library(
    auth_client: Any, fake_container: Any
) -> None:
    # Prove raw fake GPU PNG carries ComfyUI-like tEXt chunk before processing.
    raw_sample = make_synthetic_png_with_metadata()
    assert b"tEXt" in raw_sample
    assert FAKE_PNG_TEXT_VALUE in raw_sample

    ws, prj, entity_id = _seed_character(fake_container)
    # Use the real isolated SubprocessImageProcessor for decode verification.
    fake_container.visual_service._processor = SubprocessImageProcessor(
        ProcessorLimits(sandbox="off")
    )
    asyncio.run(
        fake_container.gpu_routing.save_site_setup(
            base_url="https://gpu.example.org",
            enabled=True,
            daily_image_quota=10,
            daily_lora_quota=2,
        )
    )

    style_resp = auth_client.put(
        f"/api/v1/projects/{prj}/visual-style",
        json={"theme_id": "anime-manga"},
    )
    assert style_resp.status_code == 200, style_resp.text
    assert style_resp.json()["theme_id"] == "anime-manga"

    gen = auth_client.post(
        f"/api/v1/projects/{prj}/visual-drafts",
        json={"target_kind": "entity", "target_id": entity_id, "task": "portrait", "count": 1},
    )
    assert gen.status_code == 202, gen.text
    manifest = gen.json()["manifest"]
    assert manifest["secrets_excluded"] == 1
    assert "secret heir tattoo" not in manifest["prompt"]

    ran = asyncio.run(fake_container.job_runner.run_pending())
    assert len(ran) == 1
    assert ran[0].status.value == "succeeded"
    draft_id = ran[0].result["draft_ids"][0]

    # Served image bytes must contain NO tEXt chunk and NO hidden workflow JSON.
    img_resp = auth_client.get(f"/api/v1/projects/{prj}/visual-drafts/{draft_id}/image")
    assert img_resp.status_code == 200
    assert b"tEXt" not in img_resp.content
    assert FAKE_PNG_TEXT_VALUE not in img_resp.content

    # Keep converts the draft into an immutable MediaAssetVersion + AssetLink.
    kept = auth_client.post(
        f"/api/v1/projects/{prj}/visual-drafts/{draft_id}/keep",
        json={"name": "Aria portrait"},
    )
    assert kept.status_code == 200, kept.text
    assert kept.json()["status"] == "kept"
    assert kept.json()["kept_asset_id"]
    assert kept.json()["kept_version_id"]


def test_http_gpu_job_delivers_encrypted_images_to_core(auth_client, fake_container):
    import httpx

    from backend.adapters.gpu_http import HttpGpuMediaAdapter
    from gpu_service.app import create_gpu_app
    from gpu_service.config import GpuServiceSettings

    _, prj, entity_id = _seed_character(fake_container)
    app = create_gpu_app(GpuServiceSettings(stand_in_mode=True))
    adapter = HttpGpuMediaAdapter(transport=httpx.ASGITransport(app=app))
    fake_container.visual_service._adapter = adapter
    asyncio.run(
        fake_container.gpu_routing.save_site_setup(
            base_url="https://gpu.example.org",
            enabled=True,
            daily_image_quota=10,
            daily_lora_quota=2,
        )
    )
    url = f"/api/v1/projects/{prj}/visual-drafts"
    request = {"target_kind": "entity", "target_id": entity_id, "task": "portrait", "count": 2}
    assert auth_client.post(url, json=request).status_code == 202
    (job,) = asyncio.run(fake_container.job_runner.run_pending())
    assert job.status.value == "succeeded", job.error_message
    assert job.result["count"] == 2
    for draft_id in job.result["draft_ids"]:
        image = auth_client.get(f"{url}/{draft_id}/image")
        assert image.content.startswith(b"\x89PNG")
        assert b"tEXt" not in image.content
    for output in app.state.queue.get("gpu_gen_00001").outputs:
        assert output["png_nvle1"] and "png_bytes" not in output


@pytest.mark.parametrize("outputs", [[], [{"png_bytes_len": 400}]])
def test_missing_gpu_images_fail_the_job(auth_client, fake_container, monkeypatch, outputs):
    _, prj, entity_id = _seed_character(fake_container)
    asyncio.run(
        fake_container.gpu_routing.save_site_setup(
            base_url="https://gpu.example.org",
            enabled=True,
            daily_image_quota=10,
            daily_lora_quota=2,
        )
    )

    async def empty(*args):
        return {"status": "succeeded", "outputs": outputs}

    monkeypatch.setattr(fake_container.visual_service._adapter, "submit_generate", empty)
    response = auth_client.post(
        f"/api/v1/projects/{prj}/visual-drafts",
        json={"target_kind": "entity", "target_id": entity_id, "task": "portrait"},
    )
    assert response.status_code == 202
    (job,) = asyncio.run(fake_container.job_runner.run_pending())
    assert job.status.value == "failed"


def test_visual_drafts_and_jobs_stay_in_their_what_if(auth_client, fake_container):
    _, prj, entity_id = _seed_character(fake_container)
    asyncio.run(
        fake_container.gpu_routing.save_site_setup(
            base_url="https://gpu.example.org",
            enabled=True,
            daily_image_quota=10,
            daily_lora_quota=2,
        )
    )
    base = f"/api/v1/projects/{prj}"
    branch = auth_client.post(f"{base}/what-ifs", json={"name": "Hidden heir"}).json()["id"]
    inside = {"X-Story-Branch": branch}
    url = f"{base}/visual-drafts"
    body = {"target_kind": "entity", "target_id": entity_id, "task": "portrait"}
    ids = []
    for key, headers in (("main", {}), ("alternate", inside)):
        request = {**body, "idempotency_key": key}
        started = auth_client.post(url, json=request, headers=headers)
        assert started.status_code == 202, started.text
        retry = auth_client.post(url, json=request, headers=headers)
        assert retry.json()["job_id"] == started.json()["job_id"]
        (job,) = asyncio.run(fake_container.job_runner.run_pending())
        assert job.status.value == "succeeded", job.error_message
        ids.append(job.result["draft_ids"][0])

    for headers, own, hidden in (({}, ids[0], ids[1]), (inside, ids[1], ids[0])):
        listed = auth_client.get(url, headers=headers).json()["items"]
        assert [draft["id"] for draft in listed] == [own]
        assert auth_client.get(f"{url}/{own}/image", headers=headers).status_code == 200
        assert auth_client.get(f"{url}/{hidden}/image", headers=headers).status_code == 404
        for action in ("keep", "discard", "check", "inpaint"):
            payload = {"region": [0, 0, 0.5, 0.5]} if action == "inpaint" else {}
            response = auth_client.post(f"{url}/{hidden}/{action}", headers=headers, json=payload)
            assert response.status_code == 404, response.text
    assert job.payload["branch_id"] == branch
    collision = auth_client.post(url, json={**body, "idempotency_key": "alternate"})
    assert collision.status_code == 409
    kept = auth_client.post(f"{url}/{ids[1]}/keep", headers=inside, json={})
    assert kept.status_code == 200, kept.text
