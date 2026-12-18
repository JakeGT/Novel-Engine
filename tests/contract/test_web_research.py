"""Contract tests for opt-in web research, VIA_WEB auto-keep refusal, and cited notes (ADR-027)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest

from backend.domain.delegation import (
    VIA_WEB,
    DelegationKind,
    DelegationSettings,
    OperationFacts,
    Proposal,
    Refusal,
    RuleState,
    decide,
)
from backend.domain.operations import CreateEntityOp
from backend.services.schema_service import publish_starter_schema

pytestmark = pytest.mark.contract


def test_web_research_defaults_off_and_supports_opt_in_and_notes(
    auth_client: Any, fake_container: Any
) -> None:
    ws = fake_container.settings.AUTH_LOCAL_WORKSPACE_ID
    prj = fake_container.settings.AUTH_LOCAL_PROJECT_ID
    asyncio.run(
        publish_starter_schema(
            fake_container.schema_versions,
            workspace_id=ws,
            project_id=prj,
            created_by_user_id="local-user",
        )
    )

    # Off by default for every project.
    initial = auth_client.get(f"/api/v1/projects/{prj}/research/settings")
    assert initial.status_code == 200
    assert initial.json()["enabled"] is False

    refused = auth_client.post(
        f"/api/v1/projects/{prj}/research/search",
        json={"query": "18th century brass lanterns"},
    )
    assert refused.status_code == 503

    # Configure workspace key (never returned raw) and turn on project toggle.
    ws_set = auth_client.put(
        f"/api/v1/workspaces/{ws}/research",
        json={"provider": "brave", "allow_native_search": False, "api_key": "brave_secret_9876"},
    )
    assert ws_set.status_code == 200, ws_set.text
    assert ws_set.json()["has_key"] is True
    assert ws_set.json()["key_hint"] == "9876"
    assert "brave_secret_9876" not in ws_set.text

    on = auth_client.put(f"/api/v1/projects/{prj}/research/settings", json={"enabled": True})
    assert on.status_code == 200 and on.json()["enabled"] is True

    # Rejects manuscript prose / mentions.
    bad = auth_client.post(
        f"/api/v1/projects/{prj}/research/search",
        json={"query": "Search for @Mara secret"},
    )
    assert bad.status_code == 400

    found = auth_client.post(
        f"/api/v1/projects/{prj}/research/search",
        json={"query": "18th century brass lanterns"},
    )
    assert found.status_code == 200, found.text
    hit = found.json()["hits"][0]

    saved = auth_client.post(
        f"/api/v1/projects/{prj}/research/notes",
        json={
            "query": "18th century brass lanterns",
            "url": hit["url"],
            "title": hit["title"],
            "excerpt": hit["snippet"],
            "provider": hit["provider"],
        },
    )
    assert saved.status_code == 201, saved.text
    note_id = saved.json()["id"]

    suggested = auth_client.post(
        f"/api/v1/projects/{prj}/research/notes/{note_id}/suggest",
        json={"entity_name": "Harbour Lantern", "entity_type": "Object"},
    )
    assert suggested.status_code == 201, suggested.text
    assert suggested.json()["via"] == VIA_WEB


def test_via_web_is_permanently_refused_from_auto_keep() -> None:
    story = DelegationSettings(
        rules={DelegationKind.NEW_ENTRY.value: RuleState(since=datetime.now(UTC))}
    )
    proposal = Proposal(
        status="needs_review",
        origin="model",
        intent="propose",
        via=VIA_WEB,
        main_line=True,
        stale=False,
        operations=(CreateEntityOp(id="tmp:1", type="Object", name="Brass Lantern"),),
        facts=(OperationFacts(),),
        issues=(),
    )
    decision = decide(
        proposal,
        story=story,
        workspace_forbidden=False,
        hand_approvals={DelegationKind.NEW_ENTRY.value: 5},
    )
    assert isinstance(decision, Refusal)
    assert decision.code == "web_touched"
