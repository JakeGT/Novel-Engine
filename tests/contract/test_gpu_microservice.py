"""Contract tests for the standalone gpu_service/ FastAPI app in stand-in mode (ADR-028)."""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from gpu_service.app import create_gpu_app
from gpu_service.config import GpuServiceSettings

pytestmark = pytest.mark.contract


def test_gpu_service_auth_capabilities_custom_workflow_gate_and_cancel() -> None:
    app = create_gpu_app(
        GpuServiceSettings(
            bearer_token="tok-1234",
            webhook_secret="wh-5678",
            allow_custom_workflows=False,
            stand_in_mode=True,
            worker_label="test-gpu",
        )
    )
    headers = {"Authorization": "Bearer tok-1234"}
    with TestClient(app) as client:
        assert client.get("/v1/capabilities").status_code == 401
        caps = client.get("/v1/capabilities", headers=headers)
        assert caps.status_code == 200
        assert caps.json()["allow_custom_workflows"] is False
        assert "anime-manga" in caps.json()["themes"]

        # Custom workflow refused when disabled.
        refused = client.post(
            "/v1/generate",
            headers=headers,
            json={"prompt": "test", "custom_workflow": {"1": {}}},
        )
        assert refused.status_code == 403

        # Standard curated job + LoRA train serialize through the VRAM mutex.
        g_resp = client.post(
            "/v1/generate",
            headers=headers,
            json={"theme_id": "realism", "task": "portrait", "prompt": "Mara Voss"},
        )
        t_resp = client.post(
            "/v1/loras/train",
            headers=headers,
            json={"trigger_word": "ne_mara_01", "steps": 20},
        )
        assert g_resp.status_code == 202
        assert t_resp.status_code == 202
        gid = g_resp.json()["job_id"]
        tid = t_resp.json()["job_id"]

        # Cancel is accepted cleanly.
        cancel = client.post(f"/v1/jobs/{tid}/cancel", headers=headers)
        assert cancel.status_code == 200

        # Wait via status polling until generated job finishes.
        for _ in range(50):
            st = client.get(f"/v1/jobs/{gid}", headers=headers).json()
            if st["status"] in ("succeeded", "failed", "cancelled"):
                break
            asyncio.run(asyncio.sleep(0.02))
        assert st["status"] == "succeeded"
        assert app.state.queue.max_concurrent_observed <= 1

        ev = client.get(f"/v1/jobs/{gid}/events", headers=headers)
        assert ev.status_code == 200
        assert "data:" in ev.text

    # Custom workflow allowed when explicitly enabled (BYO workspace GPU).
    byo_app = create_gpu_app(
        GpuServiceSettings(bearer_token="tok-byo", allow_custom_workflows=True, stand_in_mode=True)
    )
    with TestClient(byo_app) as client:
        ok = client.post(
            "/v1/generate",
            headers={"Authorization": "Bearer tok-byo"},
            json={"prompt": "custom", "custom_workflow": {"1": {"class_type": "SaveImage"}}},
        )
        assert ok.status_code == 202
