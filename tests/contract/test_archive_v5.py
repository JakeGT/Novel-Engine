"""Contract tests for Archive Format v5 and orphan cleanup protection (ADR-026, ADR-028)."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import timedelta
from typing import Any

import pytest

from backend.domain.comments import (
    CommentAuthorKind,
    CommentReply,
    CommentTargetKind,
    InlineComment,
    InlinePatch,
)
from backend.domain.identity import AccessScope, AuthMode
from backend.domain.operations import CreateEntityOp
from backend.domain.patches import TextAnchor
from backend.domain.research import ResearchNote
from backend.domain.visuals import (
    LoraAdapter,
    LoraDataset,
    LoraScopeKind,
    LoraStatus,
    ThemeId,
    VisualDraft,
    VisualDraftStatus,
    VisualStyle,
    VisualTask,
)
from backend.services.canon_archive import ArchiveError, _checksum
from backend.services.schema_service import publish_starter_schema
from tests.gpu_doubles import make_dummy_safetensors, make_synthetic_png_with_metadata

pytestmark = pytest.mark.contract


def _seed_v5_project(container: Any) -> dict[str, Any]:
    ws = container.settings.AUTH_LOCAL_WORKSPACE_ID
    prj = container.settings.AUTH_LOCAL_PROJECT_ID
    scope = AccessScope(
        actor_user_id="local-user",
        auth_mode=AuthMode.LOCAL,
        workspace_id=ws,
        project_id=prj,
    )

    async def _run() -> dict[str, Any]:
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
        ent = (await container.canon_repository.list_entities(workspace_id=ws, project_id=prj))[0]

        # Comment + reply + patch.
        anchor = TextAnchor(version_id="v1", start=0, end=4, quote="Aria")
        comment = InlineComment(
            workspace_id=ws,
            project_id=prj,
            id="cmt_v5_1",
            target_kind=CommentTargetKind.ENTITY,
            target_id=ent.id,
            target_field="description",
            anchor=anchor,
            author_kind=CommentAuthorKind.AUTHOR,
            body="Mention the brass clasp.",
        )
        await container.comment_store.save_comment(comment)
        await container.comment_store.add_reply(
            CommentReply(
                workspace_id=ws,
                project_id=prj,
                id="rpl_v5_1",
                comment_id=comment.id,
                author_kind=CommentAuthorKind.ASSISTANT,
                body="Added a suggested phrasing.",
            )
        )
        await container.comment_store.save_patch(
            InlinePatch(
                workspace_id=ws,
                project_id=prj,
                id="ptc_v5_1",
                comment_id=comment.id,
                target_kind=CommentTargetKind.ENTITY,
                target_id=ent.id,
                target_field="description",
                anchor=anchor,
                replacement="Aria wears a brass clasp.",
                reason="Match visual sheet",
            )
        )

        # Cited web research note.
        await container.research_store.save_note(
            ResearchNote(
                workspace_id=ws,
                project_id=prj,
                id="rnt_v5_1",
                query="brass cloak clasp medieval",
                url="https://example.org/clasp",
                title="Cloak clasps",
                excerpt="Penannular clasps held heavy wool cloaks.",
                provider="brave",
                target_kind="entity",
                target_id=ent.id,
            )
        )

        # Customized visual style.
        await container.gpu_store.save_visual_style(
            VisualStyle(
                workspace_id=ws,
                project_id=prj,
                theme_id=ThemeId.ANIME_MANGA,
                base_checkpoint="illustrious-xl-v1",
                negative_guidance="watermark, blurry",
            )
        )

        # Locked dataset bundle + active LoRA adapter + validation grid.
        bundle_bytes = b'{"dataset":"lds_v5_1"}'
        bundle_stat = container.objects.put(
            bundle_bytes, workspace_id=ws, project_id=prj, content_type="application/json"
        )
        await container.gpu_store.save_dataset(
            LoraDataset(
                workspace_id=ws,
                project_id=prj,
                id="lds_v5_1",
                entity_id=ent.id,
                scope_kind=LoraScopeKind.CHARACTER,
                trigger_word="ne_aria_01",
                items=({"asset_id": "a1", "version_id": "v1", "caption": "ne_aria_01, cloak"},),
                bundle_object_key=bundle_stat.key,
                bundle_sha256=hashlib.sha256(bundle_bytes).hexdigest(),
            )
        )
        weights = make_dummy_safetensors("ne_aria_01")
        w_stat = container.objects.put(
            weights, workspace_id=ws, project_id=prj, content_type="application/octet-stream"
        )
        grid_png = make_synthetic_png_with_metadata(color=(120, 60, 40))
        g_stat = container.objects.put(
            grid_png, workspace_id=ws, project_id=prj, content_type="image/png"
        )
        await container.gpu_store.save_adapter(
            LoraAdapter(
                workspace_id=ws,
                project_id=prj,
                id="lra_v5_1",
                dataset_id="lds_v5_1",
                entity_id=ent.id,
                scope_kind=LoraScopeKind.CHARACTER,
                name="Aria Main",
                trigger_word="ne_aria_01",
                theme_id=ThemeId.ANIME_MANGA,
                base_checkpoint="illustrious-xl-v1",
                status=LoraStatus.ACTIVE,
                weights_object_key=w_stat.key,
                weights_sha256=hashlib.sha256(weights).hexdigest(),
                weights_bytes=len(weights),
                validation_grid_key=g_stat.key,
            )
        )

        # Unkept ready draft + discarded draft.
        draft_png = make_synthetic_png_with_metadata(color=(15, 120, 180))
        d_stat = container.objects.put(
            draft_png, workspace_id=ws, project_id=prj, content_type="image/png"
        )
        await container.gpu_store.save_draft(
            VisualDraft(
                workspace_id=ws,
                project_id=prj,
                id="vdr_ready_1",
                target_kind="entity",
                target_id=ent.id,
                task=VisualTask.PORTRAIT,
                theme_id=ThemeId.ANIME_MANGA,
                status=VisualDraftStatus.READY,
                object_key=d_stat.key,
                sha256=hashlib.sha256(draft_png).hexdigest(),
            )
        )
        disc_png = make_synthetic_png_with_metadata(color=(210, 30, 30))
        disc_stat = container.objects.put(
            disc_png, workspace_id=ws, project_id=prj, content_type="image/png"
        )
        await container.gpu_store.save_draft(
            VisualDraft(
                workspace_id=ws,
                project_id=prj,
                id="vdr_disc_1",
                target_kind="entity",
                target_id=ent.id,
                task=VisualTask.PORTRAIT,
                theme_id=ThemeId.ANIME_MANGA,
                status=VisualDraftStatus.DISCARDED,
                object_key=disc_stat.key,
                sha256=hashlib.sha256(disc_png).hexdigest(),
            )
        )
        return {
            "ws": ws,
            "prj": prj,
            "weights": weights,
            "weights_key": w_stat.key,
            "grid_key": g_stat.key,
            "ready_draft_key": d_stat.key,
            "disc_draft_key": disc_stat.key,
            "bundle_key": bundle_stat.key,
        }

    return asyncio.run(_run())


def test_archive_v5_manifest_only_and_include_loras_round_trip(
    auth_client: Any, fake_container: Any
) -> None:
    info = _seed_v5_project(fake_container)
    ws, prj = info["ws"], info["prj"]

    # Default export omits binary LoRA weights and unkept visual draft blobs.
    manifest_archive = auth_client.post(f"/api/v1/projects/{prj}/archive/export").json()
    assert manifest_archive["format_version"] == "6"
    obj_keys = {obj["key"] for obj in manifest_archive["objects"]}
    assert info["weights_key"] not in obj_keys
    assert info["ready_draft_key"] not in obj_keys
    assert info["disc_draft_key"] not in obj_keys
    assert info["grid_key"] in obj_keys
    assert info["bundle_key"] in obj_keys
    assert manifest_archive["omitted_lora_weights"] == ["lra_v5_1"]
    assert len(manifest_archive["inline_comments"]) == 1
    assert len(manifest_archive["inline_comments"][0]["replies"]) == 1
    assert len(manifest_archive["inline_comments"][0]["patches"]) == 1
    assert manifest_archive["research_notes"][0]["id"] == "rnt_v5_1"
    assert manifest_archive["visual_style"]["theme_id"] == "anime-manga"

    async def _restore_manifest() -> None:
        await fake_container.archive_service.import_project(ws, "v5_manifest", manifest_archive)
        comments = await fake_container.comment_store.list_comments(ws, "v5_manifest")
        assert len(comments) == 1
        assert (
            len(await fake_container.comment_store.list_replies(ws, "v5_manifest", "cmt_v5_1")) == 1
        )
        assert (
            len(await fake_container.comment_store.list_patches(ws, "v5_manifest", "cmt_v5_1")) == 1
        )
        notes = await fake_container.research_store.list_notes(ws, "v5_manifest")
        assert [n.id for n in notes] == ["rnt_v5_1"]
        style = await fake_container.gpu_store.get_visual_style(ws, "v5_manifest")
        assert style.theme_id is ThemeId.ANIME_MANGA
        ds = await fake_container.gpu_store.get_dataset(ws, "v5_manifest", "lds_v5_1")
        assert ds is not None and ds.bundle_object_key is not None
        ad = await fake_container.gpu_store.get_adapter(ws, "v5_manifest", "lra_v5_1")
        assert ad is not None
        assert ad.status is LoraStatus.NEEDS_RETRAIN
        assert ad.weights_object_key is None

    asyncio.run(_restore_manifest())

    # Opt-in ?include_loras=true carries checksum-verified .safetensors weights.
    full_archive = auth_client.post(
        f"/api/v1/projects/{prj}/archive/export", params={"include_loras": "true"}
    ).json()
    full_keys = {obj["key"] for obj in full_archive["objects"]}
    assert info["weights_key"] in full_keys
    assert "omitted_lora_weights" not in full_archive

    # Tampered weights_sha256 must fail preflight validation before anything is written.
    tampered = {k: v for k, v in full_archive.items() if k != "checksum"}
    tampered["lora_adapters"] = [{**tampered["lora_adapters"][0], "weights_sha256": "0" * 64}]
    tampered["checksum"] = _checksum(tampered)
    with pytest.raises(ArchiveError, match="lora weights checksum mismatch"):
        asyncio.run(fake_container.archive_service.import_project(ws, "v5_bad", tampered))

    async def _restore_full() -> None:
        await fake_container.archive_service.import_project(ws, "v5_full", full_archive)
        ad = await fake_container.gpu_store.get_adapter(ws, "v5_full", "lra_v5_1")
        assert ad is not None
        assert ad.status is LoraStatus.ACTIVE
        assert ad.weights_object_key is not None
        restored_bytes = fake_container.objects.open(
            ad.weights_object_key, workspace_id=ws, project_id="v5_full"
        )
        assert restored_bytes == info["weights"]

    asyncio.run(_restore_full())


def test_orphan_scan_protects_ready_drafts_and_lora_grids_but_removes_discarded(
    fake_container: Any,
) -> None:
    info = _seed_v5_project(fake_container)
    ws, prj = info["ws"], info["prj"]

    report = asyncio.run(
        fake_container.media_service.reconcile_orphans(
            workspace_id=ws,
            project_id=prj,
            dry_run=False,
            grace=timedelta(seconds=-1),
        )
    )
    assert report.orphans_removed == 1
    remaining = {
        s.key for s in fake_container.objects.list_objects(workspace_id=ws, project_id=prj)
    }
    assert info["ready_draft_key"] in remaining
    assert info["grid_key"] in remaining
    assert info["weights_key"] in remaining
    assert info["bundle_key"] in remaining
    assert info["disc_draft_key"] not in remaining
