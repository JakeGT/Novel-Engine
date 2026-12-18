"""Unit tests for curated gpu_service workflows and NVLE1 cross-compatibility (ADR-026/028)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from backend.core.crypto import decrypt_object_stream, encrypt_object_stream, generate_dek
from gpu_service.crypto_transfer import (
    TenantLoraCache,
    TransferCryptoError,
    decrypt_stream,
    encrypt_stream,
    workspace_scratch,
)
from gpu_service.workflows import TASKS, THEMES, CompositionSlot, WorkflowParams, build_workflow

pytestmark = pytest.mark.unit


def test_all_four_themes_times_six_tasks_render_valid_workflows() -> None:
    for theme_id in THEMES:
        for task in TASKS:
            slots = (
                [
                    CompositionSlot(slot="left", entity_id="e1", region=(0.0, 0.0, 0.5, 1.0)),
                    CompositionSlot(slot="right", entity_id="e2", region=(0.5, 0.0, 0.5, 1.0)),
                ]
                if task == "scene_compose"
                else []
            )
            graph = build_workflow(
                WorkflowParams(
                    theme_id=theme_id,
                    task=task,
                    prompt="Mara holding a brass lantern on the quay",
                    width=512,
                    height=512,
                    inpaint_region=(0.1, 0.1, 0.4, 0.4) if task == "inpaint" else None,
                    composition_slots=slots,
                    loras=[{"name": "aria.safetensors", "strength": 0.8}],
                )
            )
            assert graph["meta"]["theme_id"] == theme_id
            assert graph["meta"]["task"] == task
            assert "5" in graph and graph["5"]["class_type"] == "KSampler"


def test_workflow_validation_rejects_bad_dimensions_and_regions() -> None:
    with pytest.raises(ValueError, match="multiples of 8"):
        build_workflow(WorkflowParams(theme_id="realism", task="portrait", prompt="x", width=500))
    with pytest.raises(ValueError, match="outside"):
        build_workflow(
            WorkflowParams(
                theme_id="realism",
                task="inpaint",
                prompt="x",
                inpaint_region=(0.8, 0.0, 0.5, 1.0),
            )
        )


def test_gpu_crypto_transfer_matches_core_nvle1_byte_for_byte(tmp_path: Path) -> None:
    dek = generate_dek()
    payload = os.urandom(15000)

    # Core encrypt -> gpu_service decrypt
    core_frames = list(
        encrypt_object_stream(
            [payload[:5000], payload[5000:]],
            dek=dek,
            workspace_id="ws_1",
            project_id="prj_1",
            object_key="drafts/1.png",
            chunk_size=4096,
        )
    )
    gpu_plain = b"".join(
        decrypt_stream(
            core_frames,
            dek=dek,
            workspace_id="ws_1",
            project_id="prj_1",
            object_key="drafts/1.png",
        )
    )
    assert gpu_plain == payload

    # gpu_service encrypt -> Core decrypt
    gpu_frames = list(
        encrypt_stream(
            [payload],
            dek=dek,
            workspace_id="ws_1",
            project_id="prj_1",
            object_key="loras/1.safetensors",
            chunk_size=4096,
        )
    )
    core_plain = b"".join(
        decrypt_object_stream(
            gpu_frames,
            dek=dek,
            workspace_id="ws_1",
            project_id="prj_1",
            object_key="loras/1.safetensors",
        )
    )
    assert core_plain == payload

    # Cross-tenant AAD mismatch rejected
    with pytest.raises(TransferCryptoError):
        b"".join(
            decrypt_stream(
                core_frames,
                dek=dek,
                workspace_id="ws_OTHER",
                project_id="prj_1",
                object_key="drafts/1.png",
            )
        )

    # Ephemeral scratch removed and LRU tenant eviction works
    with workspace_scratch(tmp_path / "scratch", "ws_1", "job_1") as d:
        (d / "frame.png").write_bytes(b"abc")
        assert d.exists()
    assert not d.exists()

    cache = TenantLoraCache(tmp_path / "loras", max_bytes=100)
    cache.put("ws_1", "aaa", b"1" * 60)
    cache.put("ws_2", "bbb", b"2" * 60)
    assert cache.get("ws_1", "aaa") is None
    assert cache.get("ws_2", "bbb") is not None
    assert cache.evict_workspace("ws_2") == 1
