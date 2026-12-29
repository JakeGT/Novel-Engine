"""Canon revision history, per-record history, state-at-revision, and tags (2H)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict

from backend.api.auth import get_project_scope, require_project_scope
from backend.api.dependencies import get_canon_history_service
from backend.domain.identity import AccessScope
from backend.services.canon_history_service import CanonHistoryService

router = APIRouter(prefix="/projects/{project_id}", tags=["canon-history"])


def _history_entry(entry) -> dict:
    return {
        "record_type": entry.record_type,
        "record_id": entry.record_id,
        "revision": entry.revision,
        "operation_type": entry.operation_type,
        "commit_id": entry.commit_id,
        "change": entry.change,
        "created_at": entry.created_at,
    }


def _revision(rev) -> dict:
    return {
        "revision": rev.revision,
        "commit_id": rev.commit_id,
        "expected_head": rev.expected_head,
        "result_head": rev.result_head,
        "schema_version_id": rev.schema_version_id,
        "envelope_checksum": rev.envelope_checksum,
        "operation_count": rev.operation_count,
        "created_at": rev.created_at,
        "origin": rev.origin,
        "intent": rev.intent,
        "mutation_id": rev.mutation_id,
        "actor_user_id": rev.actor_user_id,
        "decision_count": rev.decision_count,
        "evidence_count": rev.evidence_count,
        "status": rev.status,
    }


@router.get("/revisions")
async def list_revisions(
    project_id: str,
    limit: int = 50,
    offset: int = 0,
    scope: AccessScope = Depends(get_project_scope),
    history: CanonHistoryService = Depends(get_canon_history_service),
) -> dict:
    revisions = await history.list_revisions(
        scope, scope.workspace_id or "", project_id, limit=limit, offset=offset
    )
    return {"items": [_revision(r) for r in revisions]}


@router.get("/revisions/{commit_id}")
async def get_revision(
    project_id: str,
    commit_id: str,
    scope: AccessScope = Depends(get_project_scope),
    history: CanonHistoryService = Depends(get_canon_history_service),
) -> dict:
    rev = await history.get_revision(scope, scope.workspace_id or "", project_id, commit_id)
    return _revision(rev)


async def _record_history(
    project_id: str, record_type: str, record_id: str, scope, history
) -> dict:
    entries = await history.record_history(
        scope,
        scope.workspace_id or "",
        project_id,
        record_type=record_type,
        record_id=record_id,
    )
    return {"items": [_history_entry(e) for e in entries]}


@router.get("/provenance/{record_type}/{record_id}")
async def record_provenance(
    project_id: str,
    record_type: str,
    record_id: str,
    scope: AccessScope = Depends(get_project_scope),
    history: CanonHistoryService = Depends(get_canon_history_service),
) -> dict:
    """Why each change to a record exists: commit, origin, review decisions, evidence.

    ``record_type`` is one of entity, fact, belief, event, asset_link. Reviewer
    identities and notes are withheld from members who cannot write to the project.
    """
    entries = await history.record_provenance(
        scope,
        scope.workspace_id or "",
        project_id,
        record_type=record_type,
        record_id=record_id,
    )
    return {"items": [entry.model_dump(mode="json") for entry in entries]}


@router.get("/entities/{entity_id}/history")
async def entity_history(
    project_id: str,
    entity_id: str,
    scope: AccessScope = Depends(get_project_scope),
    history: CanonHistoryService = Depends(get_canon_history_service),
) -> dict:
    return await _record_history(project_id, "entity", entity_id, scope, history)


@router.get("/facts/{fact_id}/history")
async def fact_history(
    project_id: str,
    fact_id: str,
    scope: AccessScope = Depends(get_project_scope),
    history: CanonHistoryService = Depends(get_canon_history_service),
) -> dict:
    return await _record_history(project_id, "fact", fact_id, scope, history)


@router.get("/beliefs/{belief_id}/history")
async def belief_history(
    project_id: str,
    belief_id: str,
    scope: AccessScope = Depends(get_project_scope),
    history: CanonHistoryService = Depends(get_canon_history_service),
) -> dict:
    return await _record_history(project_id, "belief", belief_id, scope, history)


@router.get("/events/{event_id}/history")
async def event_history(
    project_id: str,
    event_id: str,
    scope: AccessScope = Depends(get_project_scope),
    history: CanonHistoryService = Depends(get_canon_history_service),
) -> dict:
    return await _record_history(project_id, "event", event_id, scope, history)


@router.get("/entities/{entity_id}/at-revision/{revision}")
async def entity_at_revision(
    project_id: str,
    entity_id: str,
    revision: int,
    scope: AccessScope = Depends(get_project_scope),
    history: CanonHistoryService = Depends(get_canon_history_service),
) -> dict:
    entity = await history.entity_at_revision(
        scope, scope.workspace_id or "", project_id, entity_id, revision
    )
    return {
        "id": entity.id,
        "type": entity.type,
        "name": entity.name,
        "slug": entity.slug,
        "lifecycle": entity.lifecycle.value,
        "created_revision": entity.created_revision,
        "retired_revision": entity.retired_revision,
        "attributes": entity.attributes,
    }


@router.get("/revisions/{from_revision}/diff/{to_revision}")
async def revision_diff(
    project_id: str,
    from_revision: int,
    to_revision: int,
    scope: AccessScope = Depends(get_project_scope),
    history: CanonHistoryService = Depends(get_canon_history_service),
) -> dict:
    entries = await history.diff_revisions(
        scope,
        scope.workspace_id or "",
        project_id,
        from_revision=from_revision,
        to_revision=to_revision,
    )
    return {"items": [_history_entry(e) for e in entries]}


@router.get("/facts/{fact_id}/at-revision/{revision}")
async def fact_at_revision(
    project_id: str,
    fact_id: str,
    revision: int,
    scope: AccessScope = Depends(get_project_scope),
    history: CanonHistoryService = Depends(get_canon_history_service),
) -> dict:
    fact = await history.fact_at_revision(
        scope, scope.workspace_id or "", project_id, fact_id, revision
    )
    return {
        "id": fact.id,
        "proposition": fact.proposition.model_dump(mode="json"),
        "status": fact.status.value,
        "confidence": fact.confidence,
        "provenance_id": fact.provenance_id,
        "created_revision": fact.created_revision,
        "closed_revision": fact.closed_revision,
        "valid_from": fact.valid_from,
        "valid_until": fact.valid_until,
    }


@router.get("/beliefs/{belief_id}/at-revision/{revision}")
async def belief_at_revision(
    project_id: str,
    belief_id: str,
    revision: int,
    scope: AccessScope = Depends(get_project_scope),
    history: CanonHistoryService = Depends(get_canon_history_service),
) -> dict:
    belief = await history.belief_at_revision(
        scope, scope.workspace_id or "", project_id, belief_id, revision
    )
    return {
        "id": belief.id,
        "holder_entity_id": belief.holder_entity_id,
        "proposition": belief.proposition.model_dump(mode="json"),
        "confidence": belief.confidence,
        "acquisition_provenance_id": belief.acquisition_provenance_id,
        "source_ref": belief.source_ref,
        "created_revision": belief.created_revision,
        "closed_revision": belief.closed_revision,
    }


@router.get("/events/{event_id}/at-revision/{revision}")
async def event_at_revision(
    project_id: str,
    event_id: str,
    revision: int,
    scope: AccessScope = Depends(get_project_scope),
    history: CanonHistoryService = Depends(get_canon_history_service),
) -> dict:
    event = await history.event_at_revision(
        scope, scope.workspace_id or "", project_id, event_id, revision
    )
    return {
        "id": event.id,
        "kind": event.kind,
        "name": event.name,
        "participants": [p.model_dump(mode="json") for p in event.participants],
        "location_ids": event.location_ids,
        "cause_ids": event.cause_ids,
        "outcome_ids": event.outcome_ids,
        "world_position": event.world_position,
        "provenance_id": event.provenance_id,
        "created_revision": event.created_revision,
        "retired_revision": event.retired_revision,
    }


@router.get("/tags")
async def list_tags(
    project_id: str,
    scope: AccessScope = Depends(get_project_scope),
    history: CanonHistoryService = Depends(get_canon_history_service),
) -> dict:
    tags = await history.list_tags(scope, scope.workspace_id or "", project_id)
    return {
        "items": [
            {
                "name": t.name,
                "revision": t.revision,
                "commit_id": t.commit_id,
                "created_by_user_id": t.created_by_user_id,
                "created_at": t.created_at,
                "updated_at": t.updated_at,
            }
            for t in tags
        ]
    }


class SetTagRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = ""
    revision: int | None = None


@router.post("/tags", status_code=201)
async def set_tag(
    project_id: str,
    body: SetTagRequest,
    scope: AccessScope = Depends(require_project_scope),
    history: CanonHistoryService = Depends(get_canon_history_service),
) -> dict:
    name = body.name.strip()
    tag = await history.set_tag(
        scope,
        scope.workspace_id or "",
        project_id,
        name=name,
        revision=body.revision,
    )
    return {
        "name": tag.name,
        "revision": tag.revision,
        "commit_id": tag.commit_id,
        "created_at": tag.created_at,
    }


@router.delete("/tags/{name}", status_code=204)
async def delete_tag(
    project_id: str,
    name: str,
    scope: AccessScope = Depends(require_project_scope),
    history: CanonHistoryService = Depends(get_canon_history_service),
) -> Response:
    await history.delete_tag(scope, scope.workspace_id or "", project_id, name)
    return Response(status_code=204)


@router.get("/tags/{name}/history")
async def tag_history(
    project_id: str,
    name: str,
    scope: AccessScope = Depends(get_project_scope),
    history: CanonHistoryService = Depends(get_canon_history_service),
) -> dict:
    entries = await history.tag_history(scope, scope.workspace_id or "", project_id, name)
    return {
        "items": [
            {
                "name": e.name,
                "revision": e.revision,
                "commit_id": e.commit_id,
                "replaced_at": e.replaced_at,
            }
            for e in entries
        ]
    }


class RevertPreviewRequest(BaseModel):
    from_revision: int
    to_revision: int | None = None


class RevertCommitRequest(BaseModel):
    from_revision: int
    expected_revision: int
    to_revision: int | None = None
    # A revert is high-impact: without this explicit acknowledgement it is parked
    # as a proposal awaiting review (409 ``review_required``).
    acknowledge_high_impact: bool = False


@router.post("/reverts/preview")
async def preview_revert(
    project_id: str,
    body: RevertPreviewRequest,
    scope: AccessScope = Depends(get_project_scope),
    history: CanonHistoryService = Depends(get_canon_history_service),
) -> dict:
    proposal = await history.propose_revert(
        scope,
        scope.workspace_id or "",
        project_id,
        from_revision=body.from_revision,
        to_revision=body.to_revision,
    )
    return proposal.model_dump(mode="json")


@router.post("/reverts")
async def commit_revert(
    project_id: str,
    body: RevertCommitRequest,
    scope: AccessScope = Depends(require_project_scope),
    history: CanonHistoryService = Depends(get_canon_history_service),
) -> dict:
    result = await history.commit_revert(
        scope,
        scope.workspace_id or "",
        project_id,
        from_revision=body.from_revision,
        expected_head=body.expected_revision,
        to_revision=body.to_revision,
        acknowledge_high_impact=body.acknowledge_high_impact,
    )
    return {
        "commit_id": result.commit_id,
        "revision": result.revision,
        "checksum": result.checksum,
        "status": result.status,
    }
