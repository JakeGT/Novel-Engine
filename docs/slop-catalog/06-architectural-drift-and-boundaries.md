# 06 — Architectural Drift & Boundaries

Architectural slop is code that works in isolation while quietly violating the repository's layering rules, invariants, or domain contracts (*CloudAEye Architectural Slop*). In Novel Engine, these rules are codified in `AGENTS.md` and `architecture.md`.

---

## SLOP-039 · Transport Layer Leaking Business Logic, Prompts, SQL, or Cypher

FastAPI routes or MCP handlers constructing LLM prompts, running raw SQL/Cypher queries, or duplicating service validation instead of validating input and delegating to an application service.

```python
# SLOP — API endpoint querying DB and assembling prompt directly
@router.post("/projects/{project_id}/polish")
async def polish(project_id: str, body: PolishRequest, container=Depends(get_container)):
    row = await container.db.fetch_one("SELECT content FROM texts WHERE ...")
    prompt = f"Polish dialogue in: {row['content']}"
    return await container.ai.complete(prompt)
```

```python
# CLEAN — endpoint validates DTO and delegates to service
@router.post("/projects/{project_id}/polish", response_model=PolishResponse)
async def polish(
    project_id: str,
    body: PolishRequest,
    scope: AccessScope = Depends(require_scope),
    container: Container = Depends(get_container),
) -> PolishResponse:
    result = await container.character_voice_service.polish_scene(scope, ...)
    return PolishResponse.from_domain(result)
```

- **Why it slips through:** Endpoint tests pass; architectural rules live in `AGENTS.md`, not in Python syntax.
- **Detection:** Audit imports in `backend/api/` for direct `sqlalchemy`, `neo4j`, raw SQL/Cypher, or `backend/adapters/` writes; audit `backend/domain/` for FastAPI/SQLAlchemy/adapter imports.
- **Remediation:** Keep `backend/domain/` storage- and transport-neutral, `backend/services/` orchestrating ports, and `backend/api/` strictly validating/serializing.

---

## SLOP-040 · Bypassing Canon Review / Commit Gates or Domain Validators

Writing directly to canon tables, skipping `MutationService`, or committing untrusted AI/web output (`VIA_WEB`) without passing through the review gate and single-transaction validator.

```python
# SLOP — bypasses MutationService, provenance journal, and authoritative validator
await container.canon_repository.insert_entity_directly(workspace_id, project_id, entity)
```

```python
# CLEAN — every canon write flows through a mutation set, review gate, and commit transaction
proposal = await container.mutation_service.propose(
    scope, workspace_id, project_id, operations=ops, expected_head=head, origin=OriginKind.MACHINE
)
```

- **Why it slips through:** Direct writes make tests shorter and faster to write.
- **Detection:** Audit all callers of `canon_repository` / `journal` write methods; only `MutationService` and archive restore may commit canon state.
- **Remediation:** Route every canon mutation through `MutationService` with explicit provenance and review gates.

---

## SLOP-041 · Missing Workspace / Project / Branch Scope Boundary

Querying, caching, queuing jobs, or reading artifacts by record ID alone without filtering on `(workspace_id, project_id)` (and `branch_id` for branch-scoped tables), creating cross-tenant or cross-What-If data leaks.

```python
# SLOP — omits workspace_id / project_id / entity_id ownership filter
async def get_sample(self, sample_id: str) -> VoiceSample | None:
    return await self._store.get_by_id(sample_id)
```

```python
# CLEAN — every persistence, cache, and artifact lookup carries explicit scope
async def get_sample(
    self, workspace_id: str, project_id: str, entity_id: str, sample_id: str
) -> VoiceSample | None:
    return await self._store.get_sample(workspace_id, project_id, entity_id, sample_id)
```

- **Why it slips through:** Local-mode tests have only one workspace and one project, so missing tenant predicates never fail in single-tenant tests.
- **Detection:** Inspect every store query (`WHERE id = :id`) and service lookup for missing `workspace_id`, `project_id`, and `branch_id` constraints.
- **Remediation:** Pass explicit workspace/project/branch scope at every storage, cache, job, and object boundary; add cross-entity/cross-branch isolation tests.

---

## SLOP-042 · Module Import-Time Side Effects

Opening database connections, initializing HTTP clients, downloading models, reading `.env` eagerly, or writing files during `import backend.*`.

```python
# SLOP — network/disk work at import time
settings = Settings()
http_client = httpx.AsyncClient(base_url=settings.API_URL)
```

```python
# CLEAN — construct adapters explicitly inside Container / lifespan
def build_container(settings: Settings) -> Container:
    ...
```

- **Why it slips through:** Works locally when `.env` and services are already running; breaks `make import-check` and hermetic tests.
- **Detection:** `make import-check` and inspecting top-level module statements for I/O or client instantiation.
- **Remediation:** Keep module top-levels pure (constants, types, compiled regexes, classes/functions); wire runtime resources inside `Container`.

---

## SLOP-043 · Direct Access to Private Collaborator Attributes (`._store`, `._authorize`)

Calling private `_`-prefixed attributes on another service or adapter (`self._studio._text(...)`, `container.service._adapter`) in production code instead of exposing a clean public/package method or port protocol.

```python
# SLOP — tightly coupled to another service's private internals
text = await self._studio._text(workspace_id, project_id, plan_id)  # noqa: SLF001
```

```python
# CLEAN — expose a typed method on the collaborator or shared helper
text = await self._studio.latest_scene_text(workspace_id, project_id, plan_id)
```

- **Why it slips through:** Agents often copy `noqa: SLF001` from adjacent lines instead of adding a clean method.
- **Detection:** `rg "SLF001|\._[a-z]" backend/` (excluding `self._` and test fixtures).
- **Remediation:** Promote genuinely shared cross-service operations to explicit typed methods or a dedicated helper module.

---

## SLOP-044 · Unregistered Project-Owned Tables or Unversioned Prompt Drift

Adding a new PostgreSQL table without registering it in `backend/adapters/canon_tables.py` (breaking project deletion/reset), or editing prompt text/output schemas without bumping `backend/domain/prompts.py` and regenerating snapshots.

```python
# SLOP — new migration creates `character_voices`, forgotten in canon_tables.py
# Result: deleting a project leaves orphan rows behind or fails FK checks!
```

```python
# CLEAN — register every project-owned table in backend/adapters/canon_tables.py
# and version every prompt change in backend/domain/prompts.py + snapshot update.
```

- **Why it slips through:** Feature tests rarely test full project deletion or archive round-trip unless explicitly written.
- **Detection:** Cross-check Alembic table names against `backend/adapters/canon_tables.py` and run `uv run pytest tests/prompts`.
- **Remediation:** Register new tables in `canon_tables.py` (and Archive export/restore where durable) and bump prompt versions cleanly.
