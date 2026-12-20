"""Redacted step traces for bounded internal agent runs (ADR-027)."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from backend.api.auth import get_project_scope, require_project_scope
from backend.api.dependencies import get_container
from backend.container import Container
from backend.domain.agent_harness import AgentRunEvent, AgentRunRecord
from backend.domain.errors import NotFoundError
from backend.domain.identity import AccessScope
from backend.domain.tenancy import Permission

router = APIRouter(prefix="/projects/{project_id}/agent-runs", tags=["agent-runs"])


class AgentRunEventModel(BaseModel):
    seq: int
    kind: str
    name: str
    outcome: str
    label: str
    duration_ms: float
    tokens_delta: int
    created_at: datetime


class AgentRunModel(BaseModel):
    id: str
    mode: str
    status: str
    branch_id: str | None = None
    target_kind: str | None = None
    target_id: str | None = None
    job_id: str | None = None
    rounds_used: int
    tool_calls_used: int
    prompt_tokens: int
    completion_tokens: int
    web_touched: bool
    summary: str
    error_code: str | None = None
    created_at: datetime
    finished_at: datetime | None = None


class AgentRunListModel(BaseModel):
    items: list[AgentRunModel]


class AgentRunDetailModel(AgentRunModel):
    events: list[AgentRunEventModel]


def _run_model(run: AgentRunRecord) -> AgentRunModel:
    return AgentRunModel(
        id=run.id,
        mode=run.mode.value,
        status=run.status.value,
        branch_id=run.branch_id,
        target_kind=run.target_kind,
        target_id=run.target_id,
        job_id=run.job_id,
        rounds_used=run.rounds_used,
        tool_calls_used=run.tool_calls_used,
        prompt_tokens=run.prompt_tokens,
        completion_tokens=run.completion_tokens,
        web_touched=run.web_touched,
        summary=run.summary,
        error_code=run.error_code,
        created_at=run.created_at,
        finished_at=run.finished_at,
    )


def _event_model(event: AgentRunEvent) -> AgentRunEventModel:
    return AgentRunEventModel(
        seq=event.seq,
        kind=event.kind,
        name=event.name,
        outcome=event.outcome,
        label=event.label,
        duration_ms=event.duration_ms,
        tokens_delta=event.tokens_delta,
        created_at=event.created_at,
    )


async def _authorize_read(container: Container, scope: AccessScope, project_id: str) -> None:
    if container.settings.is_hosted and container.tenancy_service is not None:
        await container.tenancy_service.require_project(
            scope, scope.workspace_id or "", project_id, Permission.PROJECT_READ
        )


@router.get("", response_model=AgentRunListModel)
async def list_agent_runs(
    project_id: str,
    job_id: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=20, ge=1, le=100),
    scope: AccessScope = Depends(get_project_scope),
    container: Container = Depends(get_container),
) -> AgentRunListModel:
    """List redacted agent run traces for a story."""
    await _authorize_read(container, scope, project_id)
    store = container.agent_run_store
    if store is None:
        return AgentRunListModel(items=[])
    runs = await store.list_runs(scope.workspace_id or "", project_id, job_id=job_id, limit=limit)
    return AgentRunListModel(items=[_run_model(run) for run in runs])


@router.get("/{run_id}", response_model=AgentRunDetailModel)
async def get_agent_run(
    project_id: str,
    run_id: str,
    scope: AccessScope = Depends(get_project_scope),
    container: Container = Depends(get_container),
) -> AgentRunDetailModel:
    """Fetch one redacted agent run and its ordered plain-language step events."""
    await _authorize_read(container, scope, project_id)
    store = container.agent_run_store
    if store is None:
        raise NotFoundError("That run was not found.")
    run = await store.get_run(scope.workspace_id or "", project_id, run_id)
    if run is None:
        raise NotFoundError("That run was not found.")
    events = await store.list_events(scope.workspace_id or "", project_id, run_id)
    base = _run_model(run)
    return AgentRunDetailModel(
        **base.model_dump(),
        events=[_event_model(evt) for evt in events],
    )


class StartWhatIfAgentRequest(BaseModel):
    goal: str
    title: str = ""
    max_rounds: int = 8
    max_tokens: int = 32_000
    idempotency_key: str = ""
    confirmed_tokens: int | None = None


class StartWhatIfAgentResponse(BaseModel):
    job_id: str
    what_if_id: str
    branch_name: str
    estimated_tokens: int


@router.post("/what-if", status_code=202, response_model=StartWhatIfAgentResponse)
async def start_what_if_agent(
    project_id: str,
    body: StartWhatIfAgentRequest,
    scope: AccessScope = Depends(require_project_scope),
    container: Container = Depends(get_container),
) -> StartWhatIfAgentResponse:
    """Fork a dedicated What-If branch and start a bounded autonomous exploration job."""
    svc = container.what_if_agent
    if svc is None:
        from backend.domain.errors import CapabilityUnavailableError

        raise CapabilityUnavailableError("What-if explorations are not available right now.")
    job, branch, estimated = await svc.start(
        scope,
        scope.workspace_id or "",
        project_id,
        goal=body.goal,
        title=body.title,
        max_rounds=body.max_rounds,
        max_tokens=body.max_tokens,
        idempotency_key=body.idempotency_key,
        confirmed_tokens=body.confirmed_tokens,
    )
    return StartWhatIfAgentResponse(
        job_id=job.id,
        what_if_id=branch.id,
        branch_name=branch.name,
        estimated_tokens=estimated,
    )
