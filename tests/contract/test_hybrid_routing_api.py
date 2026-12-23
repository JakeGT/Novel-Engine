"""Contract tests for ADR-029 HTTP endpoints: custom endpoints, workspace/project role routes, and hosted AUP."""

from __future__ import annotations

import pytest

from tests.contract.test_workspace_scope import (
    _create_project,
    _create_workspace,
    _hosted_login,
    _publish_schema,
)

pytestmark = pytest.mark.contract


def _setup(client, container, slug: str = "hybrid-ws") -> tuple[dict[str, str], str]:
    csrf = _hosted_login(client, container)
    workspace_id = _create_workspace(client, csrf, slug)
    project_id = _create_project(client, csrf, workspace_id, "novel")
    _publish_schema(client, csrf, workspace_id, project_id)
    return {"X-CSRF-Token": csrf, "X-Workspace-Id": workspace_id}, project_id


def test_custom_endpoints_crud_and_role_route_cascade_over_http(
    hosted_client, hosted_container, monkeypatch
) -> None:
    # Stub DNS resolution inside core.ssrf so the hermetic test needs no network.
    monkeypatch.setattr(
        "backend.core.ssrf._default_resolver",
        lambda host, port: ["93.184.216.34"],
    )
    headers, project_id = _setup(hosted_client, hosted_container)

    # Connect OpenRouter key for default provider.
    cred = hosted_client.post(
        "/api/v1/credentials",
        json={"provider": "openrouter", "label": "OpenRouter", "key": "sk-or-secret-key-0001"},
        headers=headers,
    )
    assert cred.status_code == 201

    # Private / http custom URLs are rejected in hosted mode.
    bad = hosted_client.post(
        "/api/v1/ai/endpoints",
        json={"label": "Bad", "base_url": "http://127.0.0.1:8000/v1"},
        headers=headers,
    )
    assert bad.status_code == 400

    # Create a valid HTTPS custom endpoint with an API key (redacted in responses).
    created = hosted_client.post(
        "/api/v1/ai/endpoints",
        json={
            "label": "Featherless ZDR",
            "base_url": "https://api.featherless.example/v1",
            "structured_mode": "prompted",
            "supports_images": True,
            "supports_streaming": True,
            "api_key": "sk-zdr-topsecret-9999",
        },
        headers=headers,
    )
    assert created.status_code == 201, created.text
    ep = created.json()
    assert ep["label"] == "Featherless ZDR"
    assert ep["has_api_key"] is True
    assert ep["key_hint"] == "••••9999"
    assert "topsecret" not in created.text

    listed = hosted_client.get("/api/v1/ai/endpoints", headers=headers)
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [ep["id"]]

    # Set workspace-wide check role to custom endpoint at low reasoning effort.
    ws_role = hosted_client.put(
        "/api/v1/ai/roles/check",
        json={
            "provider": ep["provider_id"],
            "model": "deepseek-v4.1-flash-1214-abliterated",
            "reasoning_effort": "low",
        },
        headers=headers,
    )
    assert ws_role.status_code == 200, ws_role.text
    ws_body = ws_role.json()
    resolved_check = next(item for item in ws_body["resolved"] if item["role"] == "check")
    assert resolved_check["provider"] == ep["provider_id"]
    assert resolved_check["provider_label"] == "Featherless ZDR"
    assert resolved_check["model"] == "deepseek-v4.1-flash-1214-abliterated"
    assert resolved_check["reasoning_effort"] == "low"
    assert resolved_check["source"] == "workspace"

    # Set project-level draft override.
    proj_role = hosted_client.put(
        f"/api/v1/ai/projects/{project_id}/roles/draft",
        json={
            "provider": "openrouter",
            "model": "moonshotai/kimi-k3.1-pro",
            "reasoning_effort": "default",
        },
        headers=headers,
    )
    assert proj_role.status_code == 200, proj_role.text
    proj_body = proj_role.json()
    resolved_draft = next(item for item in proj_body["resolved"] if item["role"] == "draft")
    assert resolved_draft["model"] == "moonshotai/kimi-k3.1-pro"
    assert resolved_draft["source"] == "project"
    # Project view still inherits workspace check override.
    proj_check = next(item for item in proj_body["resolved"] if item["role"] == "check")
    assert proj_check["model"] == "deepseek-v4.1-flash-1214-abliterated"
    assert proj_check["source"] == "workspace"

    # Clear project draft override -> falls back to workspace default.
    cleared = hosted_client.delete(
        f"/api/v1/ai/projects/{project_id}/roles/draft",
        headers=headers,
    )
    assert cleared.status_code == 200
    assert cleared.json()["overrides"] == []

    # Delete custom endpoint -> removes workspace check override cleanly.
    deleted = hosted_client.delete(f"/api/v1/ai/endpoints/{ep['id']}", headers=headers)
    assert deleted.status_code == 200
    after = hosted_client.get("/api/v1/ai/roles", headers=headers).json()
    assert after["overrides"] == []


def test_hosted_aup_status_and_acceptance_over_http(hosted_client, hosted_container) -> None:
    hosted_container.settings.HOSTED_AUP_REQUIRED = True
    hosted_container.settings.HOSTED_AUP_VERSION = "2026-12-19"
    headers, _ = _setup(hosted_client, hosted_container, slug="aup-ws")

    before = hosted_client.get("/api/v1/ai/aup", headers=headers)
    assert before.status_code == 200
    assert before.json()["required"] is True
    assert before.json()["accepted"] is False

    accepted = hosted_client.post("/api/v1/ai/aup/accept", headers=headers)
    assert accepted.status_code == 200
    assert accepted.json()["accepted"] is True
    assert accepted.json()["accepted_at"] is not None

    after = hosted_client.get("/api/v1/ai/aup", headers=headers)
    assert after.status_code == 200
    assert after.json()["accepted"] is True


def test_moving_custom_endpoint_requires_replacing_or_clearing_key(
    hosted_client, hosted_container, monkeypatch
):
    monkeypatch.setattr("backend.core.ssrf._default_resolver", lambda host, port: ["93.184.216.34"])
    headers, _ = _setup(hosted_client, hosted_container)
    path = "/api/v1/ai/endpoints"
    original = {"label": "Original", "base_url": "https://one.example/v1"}
    created = hosted_client.post(
        path, headers=headers, json={**original, "api_key": "original-1234"}
    )
    assert created.status_code == 201
    url = f"{path}/{created.json()['id']}"
    same = hosted_client.put(
        url, headers=headers, json={**original, "base_url": original["base_url"] + "/"}
    )
    assert same.json()["key_hint"] == "••••1234"

    moved = {"label": "Moved", "base_url": "https://two.example/v1"}
    rejected = hosted_client.put(url, headers=headers, json={**moved, "api_key": "  "})
    assert rejected.status_code == 400
    assert hosted_client.get(path, headers=headers).json() == [same.json()]

    changed = hosted_client.put(url, headers=headers, json={**moved, "api_key": "replacement-5678"})
    assert changed.json()["key_hint"] == "••••5678"
    cleared = hosted_client.put(url, headers=headers, json={**original, "clear_api_key": True})
    assert cleared.json()["has_api_key"] is False
