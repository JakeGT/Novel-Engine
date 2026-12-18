"""Contract tests for /site/gpu-setup and /workspaces/{id}/gpu-endpoint APIs (ADR-028)."""

from __future__ import annotations

from typing import Any

import pytest

pytestmark = pytest.mark.contract


def test_gpu_settings_api_never_returns_raw_secrets(auth_client: Any, fake_container: Any) -> None:
    ws = fake_container.settings.AUTH_LOCAL_WORKSPACE_ID
    saved_ws = auth_client.put(
        f"/api/v1/workspaces/{ws}/gpu-endpoint",
        json={
            "base_url": "http://127.0.0.1:9001",
            "enabled": True,
            "allow_custom_workflows": True,
            "bearer_token": "super-secret-gpu-token-4321",
        },
    )
    assert saved_ws.status_code == 200, saved_ws.text
    data = saved_ws.json()
    assert data["bearer_set"] is True
    assert data["bearer_hint"] == "4321"
    assert "super-secret-gpu-token-4321" not in saved_ws.text

    fetched = auth_client.get(f"/api/v1/workspaces/{ws}/gpu-endpoint")
    assert fetched.status_code == 200
    assert "super-secret-gpu-token-4321" not in fetched.text
