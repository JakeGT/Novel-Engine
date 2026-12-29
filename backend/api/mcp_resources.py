"""Read-only MCP Resources and reusable MCP Prompts using official mcp.types (ADR-033, MCP-001)."""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import Any
from urllib.parse import parse_qs, urlsplit

import mcp.types as mcp_types
from fastapi.encoders import jsonable_encoder

from backend.domain.access_keys import AccessKeyScope
from backend.domain.errors import ForbiddenError, NotFoundError, ValidationError
from backend.domain.tenancy import Permission
from backend.services.access_key_service import MachineCaller

RESOURCE_TEMPLATES: tuple[mcp_types.ResourceTemplate, ...] = (
    mcp_types.ResourceTemplate(
        uri_template="novel://stories",
        name="stories",
        title="Accessible stories",
        description="Stories this access key can read.",
        mime_type="application/json",
    ),
    mcp_types.ResourceTemplate(
        uri_template="novel://stories/{story_id}/bible",
        name="story-bible",
        title="Story bible",
        description=(
            "Active canon entries for a story. Append ?as_known_by=<entity_id> to restrict "
            "facts and details strictly to one character's point of view."
        ),
        mime_type="application/json",
    ),
    mcp_types.ResourceTemplate(
        uri_template="novel://stories/{story_id}/plan",
        name="story-plan",
        title="Story plan",
        description="Arcs, beats, scenes, and threads in reading order.",
        mime_type="application/json",
    ),
    mcp_types.ResourceTemplate(
        uri_template="novel://stories/{story_id}/manuscript",
        name="story-manuscript",
        title="Compiled manuscript",
        description="Continuous story manuscript in Markdown reading order.",
        mime_type="text/markdown",
    ),
    mcp_types.ResourceTemplate(
        uri_template="novel://stories/{story_id}/revision-inbox",
        name="revision-inbox",
        title="Revision inbox",
        description="Unified [TK] markers, ripple notes, open comments, and unaddressed findings.",
        mime_type="application/json",
    ),
    mcp_types.ResourceTemplate(
        uri_template="novel://stories/{story_id}/dossiers/{dossier_id}",
        name="world-dossier",
        title="World research dossier",
        description="Cited real-world research dossier and parallel mapping metadata.",
        mime_type="application/json",
    ),
)

PROMPTS: dict[str, mcp_types.Prompt] = {
    "bootstrap-parallel-world": mcp_types.Prompt(
        name="bootstrap-parallel-world",
        title="Bootstrap a real-world or parallel setting",
        description=(
            "Research a real city or region (such as Exeter or Bristol), build a cited World "
            "Dossier with a Parallelism Dial, and queue a VIA_WEB review proposal."
        ),
        arguments=[
            mcp_types.PromptArgument(
                name="anchor_place",
                description="Real-world anchor city or region (e.g. 'Exeter, Devon').",
                required=True,
            ),
            mcp_types.PromptArgument(
                name="era_genre",
                description="Target era and genre (e.g. '1840s gaslamp harbour mystery').",
                required=False,
            ),
            mcp_types.PromptArgument(
                name="parallelism_mode",
                description="One of real_world, fictional_parallel, or loose_inspiration.",
                required=False,
            ),
        ],
    ),
    "draft-scene-with-voices": mcp_types.Prompt(
        name="draft-scene-with-voices",
        title="Draft a scene using voices and beats",
        description=(
            "Inspect POV-safe scene context, character voice profiles, and the beat sheet, "
            "then draft or continue the scene and optionally polish character dialogue."
        ),
        arguments=[
            mcp_types.PromptArgument(name="story_id", description="Story id.", required=True),
            mcp_types.PromptArgument(name="scene_id", description="Scene plan id.", required=True),
        ],
    ),
    "revise-chapter-pass": mcp_types.Prompt(
        name="revise-chapter-pass",
        title="Run a structured chapter revision pass",
        description=(
            "Walk open [TK] markers, ripple notes, deterministic continuity checks, and beta "
            "reader feedback to propose targeted surgical prose patches."
        ),
        arguments=[
            mcp_types.PromptArgument(name="story_id", description="Story id.", required=True),
            mcp_types.PromptArgument(
                name="focus",
                description="Optional chapter or revision focus (e.g. 'pacing and dialogue').",
                required=False,
            ),
        ],
    ),
}


async def _accessible_stories(container: Any, caller: MachineCaller) -> list[dict[str, str]]:
    if not caller.has_scope(AccessKeyScope.READ_ONLY):
        raise ForbiddenError("This key cannot read stories.")
    ws = caller.key.workspace_id
    if not container.settings.is_hosted:
        pid = container.settings.AUTH_LOCAL_PROJECT_ID
        if caller.key.project_id is not None and caller.key.project_id != pid:
            return []
        return [{"id": pid, "name": "Local story"}]
    scope = caller.scope(None)
    projects = await container.tenancy_service.list_projects(scope, ws)
    if caller.key.project_id is not None:
        projects = [p for p in projects if p.id == caller.key.project_id]
    return [{"id": p.id, "name": p.name} for p in projects]


async def _authorize_story(
    container: Any, caller: MachineCaller, story_id: str
) -> tuple[Any, str, str]:
    if not caller.has_scope(AccessKeyScope.READ_ONLY):
        raise ForbiddenError("This key cannot read stories.")
    if caller.key.project_id is not None and caller.key.project_id != story_id:
        raise NotFoundError("That story was not found.")
    scope = caller.scope(story_id)
    ws = scope.workspace_id or ""
    if not container.settings.is_hosted:
        if story_id != container.settings.AUTH_LOCAL_PROJECT_ID:
            raise NotFoundError("That story was not found.")
        return scope, ws, story_id
    await container.tenancy_service.require_project(scope, ws, story_id, Permission.PROJECT_READ)
    return scope, ws, story_id


async def list_resources(container: Any, caller: MachineCaller) -> list[dict[str, Any]]:
    stories = await _accessible_stories(container, caller)
    resources: list[mcp_types.Resource] = [
        mcp_types.Resource(
            uri="novel://stories",  # type: ignore[arg-type]
            name="stories",
            title="Accessible stories",
            description="Every story this access key can read.",
            mime_type="application/json",
        )
    ]
    for s in stories:
        sid, sname = s["id"], s["name"]
        resources.extend(
            [
                mcp_types.Resource(
                    uri=f"novel://stories/{sid}/bible",  # type: ignore[arg-type]
                    name=f"{sid}-bible",
                    title=f"{sname} — Story bible",
                    mime_type="application/json",
                ),
                mcp_types.Resource(
                    uri=f"novel://stories/{sid}/plan",  # type: ignore[arg-type]
                    name=f"{sid}-plan",
                    title=f"{sname} — Story plan",
                    mime_type="application/json",
                ),
                mcp_types.Resource(
                    uri=f"novel://stories/{sid}/manuscript",  # type: ignore[arg-type]
                    name=f"{sid}-manuscript",
                    title=f"{sname} — Manuscript",
                    mime_type="text/markdown",
                ),
                mcp_types.Resource(
                    uri=f"novel://stories/{sid}/revision-inbox",  # type: ignore[arg-type]
                    name=f"{sid}-revision-inbox",
                    title=f"{sname} — Revision inbox",
                    mime_type="application/json",
                ),
            ]
        )
    return [r.model_dump(mode="json", by_alias=True, exclude_none=True) for r in resources]


def list_resource_templates() -> list[dict[str, Any]]:
    return [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in RESOURCE_TEMPLATES]


async def read_resource(
    container: Any, caller: MachineCaller, uri: str
) -> tuple[dict[str, Any], str]:
    """Read a scoped ``novel://`` resource URI. Returns ``(mcp_result_dict, metric_label)``."""
    parsed = urlsplit(uri)
    if parsed.scheme != "novel" or parsed.netloc != "stories":
        raise NotFoundError("Unknown resource URI.")
    parts = [p for p in parsed.path.split("/") if p]
    qs = parse_qs(parsed.query)

    if not parts:
        stories = await _accessible_stories(container, caller)
        content = mcp_types.TextResourceContents(
            uri=uri,  # type: ignore[arg-type]
            mime_type="application/json",
            text=json.dumps({"stories": stories}, ensure_ascii=False),
        )
        return (
            {"contents": [content.model_dump(mode="json", by_alias=True, exclude_none=True)]},
            "resource:stories",
        )

    story_id = parts[0]
    scope, ws, prj = await _authorize_story(container, caller, story_id)
    tail = parts[1:]

    if tail == ["bible"]:
        raw_pov = qs.get("as_known_by")
        as_known_by = raw_pov[0] if raw_pov else None
        entities = await container.canon_repository.list_entities(
            workspace_id=ws, project_id=prj, limit=500
        )
        if as_known_by:
            # POV-safe filtered bible: strip secret attributes, aliases, unknown secrets, and unmet entries!
            knowledge = await container.knowledge_service.character(scope, ws, prj, as_known_by)
            visible_ids: set[str] = {as_known_by}
            known_facts: list[dict[str, Any]] = []
            for fact, how in knowledge.knows:
                prop = fact.proposition
                visible_ids.add(prop.subject_id)
                target_eid = getattr(prop.object, "entity_id", None)
                if target_eid:
                    visible_ids.add(target_eid)
                known_facts.append(
                    {
                        "id": fact.id,
                        "subject_id": prop.subject_id,
                        "predicate": prop.predicate,
                        "object": prop.object.model_dump(mode="json"),
                        "known_because": how,
                    }
                )
            believed_records = [belief for belief, _ in knowledge.wrong] + list(
                knowledge.unconfirmed
            )
            beliefs: list[dict[str, Any]] = []
            for belief in believed_records:
                prop = belief.proposition
                visible_ids.add(prop.subject_id)
                target_eid = getattr(prop.object, "entity_id", None)
                if target_eid:
                    visible_ids.add(target_eid)
                beliefs.append(
                    {
                        "id": belief.id,
                        "subject_id": prop.subject_id,
                        "predicate": prop.predicate,
                        "object": prop.object.model_dump(mode="json"),
                        "confidence": belief.confidence,
                    }
                )
            payload: dict[str, Any] = {
                "story": prj,
                "as_known_by": as_known_by,
                "entries": [
                    {"id": e.id, "type": e.type, "name": e.name}
                    for e in entities
                    if e.lifecycle.value == "active" and e.id in visible_ids
                ],
                "known_facts": known_facts,
                "beliefs": beliefs,
            }
        else:
            payload = {
                "story": prj,
                "entries": [
                    {
                        "id": e.id,
                        "type": e.type,
                        "name": e.name,
                        "aliases": list(e.aliases),
                        "attributes": dict(e.attributes),
                    }
                    for e in entities
                    if e.lifecycle.value == "active"
                ],
            }
        content = mcp_types.TextResourceContents(
            uri=uri,  # type: ignore[arg-type]
            mime_type="application/json",
            text=json.dumps(jsonable_encoder(payload), ensure_ascii=False),
        )
        return (
            {"contents": [content.model_dump(mode="json", by_alias=True, exclude_none=True)]},
            "resource:bible",
        )

    if tail == ["plan"]:
        reading = await container.plan_service.outline(scope, ws, prj)
        payload = {
            "story": prj,
            "items": [
                {
                    "id": it.id,
                    "kind": it.kind.value,
                    "title": it.title,
                    "summary": it.summary,
                    "parent_id": it.parent_id,
                    "position": it.position,
                }
                for it in reading.items
            ],
        }
        content = mcp_types.TextResourceContents(
            uri=uri,  # type: ignore[arg-type]
            mime_type="application/json",
            text=json.dumps(jsonable_encoder(payload), ensure_ascii=False),
        )
        return (
            {"contents": [content.model_dump(mode="json", by_alias=True, exclude_none=True)]},
            "resource:plan",
        )

    if tail == ["manuscript"]:
        data, _media_type, _filename = await container.manuscript_service.export(
            scope,
            ws,
            prj,
            export_format="markdown",
            grouping="beats_as_chapters",
            tk_mode="keep",
        )
        content = mcp_types.TextResourceContents(
            uri=uri,  # type: ignore[arg-type]
            mime_type="text/markdown",
            text=data.decode("utf-8", errors="replace"),
        )
        return (
            {"contents": [content.model_dump(mode="json", by_alias=True, exclude_none=True)]},
            "resource:manuscript",
        )

    if tail == ["revision-inbox"]:
        data = await container.revision_inbox_service.inbox(scope, ws, prj)
        payload = {
            "story": prj,
            "counts": {
                "tk_markers": data.tk_count,
                "ripple_notes": data.open_ripple_count,
                "open_comments": data.open_comment_count,
                "resolved": data.resolved_count,
            },
            "tk_markers": [asdict(m) for m in data.tk_markers[:50]],
            "ripple_notes": [asdict(r) for r in data.ripple_notes[:50]],
            "open_comments": [asdict(c) for c in data.comments[:50]],
        }
        content = mcp_types.TextResourceContents(
            uri=uri,  # type: ignore[arg-type]
            mime_type="application/json",
            text=json.dumps(jsonable_encoder(payload), ensure_ascii=False),
        )
        return (
            {"contents": [content.model_dump(mode="json", by_alias=True, exclude_none=True)]},
            "resource:revision-inbox",
        )

    if len(tail) == 2 and tail[0] == "dossiers":
        dossier = await container.world_research_service.get_dossier(scope, ws, prj, tail[1])
        payload = {
            "story": prj,
            "id": dossier.id,
            "anchor_query": dossier.anchor_query,
            "parallelism_mode": dossier.parallelism_mode.value,
            "effort": dossier.effort.value,
            "status": dossier.status.value,
            "content": dossier.content.model_dump(mode="json"),
        }
        content = mcp_types.TextResourceContents(
            uri=uri,  # type: ignore[arg-type]
            mime_type="application/json",
            text=json.dumps(jsonable_encoder(payload), ensure_ascii=False),
        )
        return (
            {"contents": [content.model_dump(mode="json", by_alias=True, exclude_none=True)]},
            "resource:dossier",
        )

    raise NotFoundError("Unknown resource URI.")


def list_prompts() -> list[dict[str, Any]]:
    return [p.model_dump(mode="json", by_alias=True, exclude_none=True) for p in PROMPTS.values()]


def get_prompt(name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    prompt = PROMPTS.get(name)
    if prompt is None:
        raise ValidationError(f"Unknown prompt {name!r}.")
    args = arguments or {}
    if name == "bootstrap-parallel-world":
        anchor = str(args.get("anchor_place") or "").strip()
        if not anchor:
            raise ValidationError("anchor_place is required.")
        era = str(args.get("era_genre") or "contemporary realistic fiction").strip()
        mode = str(args.get("parallelism_mode") or "fictional_parallel").strip()
        text = (
            f"Use `run_world_research_dossier` for anchor_query={anchor!r}, "
            f"era_genre_brief={era!r}, and parallelism_mode={mode!r}. "
            "Poll `get_job_status` until complete, inspect the cited dossier with "
            "`get_world_dossier`, review reliability tiers (gazetteer, historical, local_lore), "
            "and call `seed_world_dossier_to_review` so the author can review the VIA_WEB batch."
        )
    elif name == "draft-scene-with-voices":
        sid = str(args.get("story_id") or "").strip()
        scid = str(args.get("scene_id") or "").strip()
        if not sid or not scid:
            raise ValidationError("story_id and scene_id are required.")
        text = (
            f"For story {sid!r}, scene {scid!r}: 1) call `get_scene_context` to load POV-safe "
            "facts and guardrails; 2) call `get_beat_sheet` and `get_character_voice` for each "
            "speaking character; 3) launch `draft_scene` (mode='whole' or 'continue' with "
            "polish_voices=true); 4) follow `get_job_status` until the draft is ready."
        )
    else:
        sid = str(args.get("story_id") or "").strip()
        if not sid:
            raise ValidationError("story_id is required.")
        focus = str(args.get("focus") or "continuity, [TK] markers, and pacing").strip()
        text = (
            f"For story {sid!r} (focus: {focus}): 1) read `novel://stories/{sid}/revision-inbox` "
            "and call `get_pacing` + `run_checks`; 2) inspect any `list_beta_runs` reports; "
            "3) propose targeted surgical fixes via `propose_prose_patch` or leave ripple notes "
            "via `add_inline_comment`."
        )
    msg = mcp_types.PromptMessage(
        role="user",
        content=mcp_types.TextContent(type="text", text=text),
    )
    res = mcp_types.GetPromptResult(description=prompt.description, messages=[msg])
    return res.model_dump(mode="json", by_alias=True, exclude_none=True)


__all__ = [
    "PROMPTS",
    "RESOURCE_TEMPLATES",
    "get_prompt",
    "list_prompts",
    "list_resource_templates",
    "list_resources",
    "read_resource",
]
