# 02 — Type Safety & Linter Evasion

When a coding agent hits a compiler or linter error late in a turn, the fastest way to make the command exit `0` is to silence the checker instead of fixing the underlying contract. These patterns pass `mypy`, `tsc`, `ruff`, and `eslint` while disabling the safety net they exist to provide.

---

## SLOP-009 · `Any` Laundering in Core Python Interfaces & Containers

Annotating service fields, repositories, or helper signatures as `Any` turns off `mypy` across every caller — allowing wrong keyword arguments, renamed attributes, and enum-vs-string mismatches to crash in production.

```python
# SLOP
@dataclass
class Container:
    character_voice_service: Any = None
    world_research_service: Any = None
    comment_service: Any = None
```

```python
# CLEAN
@dataclass
class Container:
    character_voice_service: CharacterVoiceService | None = None
    world_research_service: WorldResearchService | None = None
    comment_service: CommentService | None = None
```

- **Why it slips through:** `mypy` treats `Any` as universally compatible and skips attribute/signature checking on every downstream call.
- **Detection:** Audit `: Any` on dataclass/container attributes, function parameters, and return types outside genuine dynamic JSON boundaries.
- **Remediation:** Import concrete service/protocol types under `if TYPE_CHECKING:` (with `from __future__ import annotations`) so zero runtime circular imports occur while `mypy` verifies every call site.

---

## SLOP-010 · Unsafe TypeScript Casts (`as any`, `as unknown as T`)

"Type laundering" forces an incompatible value through `tsc` without runtime verification, typically at network or DOM boundaries where data is least trustworthy.

```ts
// SLOP
const payload = (await res.json()) as any
const dossier = raw as unknown as WorldDossier
```

```ts
// CLEAN
const raw: unknown = await res.json()
const dossier = parseWorldDossier(raw) // runtime type guard or generated OpenAPI schema type
```

- **Why it slips through:** Satisfies `tsc --noEmit` immediately with zero extra code.
- **Detection:** `rg "as any\b|as unknown as\b" frontend/src/`.
- **Remediation:** Narrow `unknown` with explicit type guards or rely on generated OpenAPI DTOs (`frontend/src/api/schema.ts`).

---

## SLOP-011 · Unexplained Checker Suppressions (`@ts-ignore`, `# type: ignore`, `# noqa`, `eslint-disable`)

Silences static analysis without explaining why the suppression is sound or narrowing which rule is ignored.

```python
# SLOP
result = compute(payload)  # type: ignore
```

```python
# CLEAN — narrow error code + concrete reason, or fix the type
result = compute(payload)  # type: ignore[arg-type]  # upstream httpx stub omits timeout=None
```

```ts
// SLOP
// @ts-ignore
onChange(event.target.value)
```

```ts
// CLEAN — fix the prop type, or if genuinely unavoidable use @ts-expect-error with reason
onChange(event.currentTarget.value)
```

- **Why it slips through:** Turns failing CI red into green in one comment.
- **Detection:** Bare `# type: ignore` (no `[code]`), `# noqa` (no rule code), `@ts-ignore`, `@ts-nocheck`, or `eslint-disable` without justification.
- **Remediation:** Fix the underlying type/lint issue first; if a third-party stub bug forces suppression, narrow to the exact error code and document why.

---

## SLOP-012 · `getattr` / `hasattr` Duct Tape Instead of Typed Contracts

Uses stringly-typed reflection to probe attributes on domain objects instead of typing the object properly. Hides renames and silently falls back to `None` when a field does not exist.

```python
# SLOP
reversible = getattr(change, "reversible", True)  # bug: attribute is actually inverse_operation!
note = getattr(change, "note", "")                # bug: attribute is actually reason!
```

```python
# CLEAN
reversible = change.inverse_operation is not None
note = change.reason
```

- **Why it slips through:** Never raises `AttributeError`; returns the wrong fallback silently.
- **Detection:** Python AST scan for `getattr(obj, "...")` and `hasattr(obj, "...")` outside serialization/adapter edges.
- **Remediation:** Type the parameter and access attributes directly so `mypy` catches every rename or mismatch.

---

## SLOP-013 · Redundant Type Coercion on Already-Typed Values

Calls `str(x)`, `int(x)`, `String(x)`, `Number(x)`, or `Boolean(x)` on values whose static type already guarantees that primitive. Adds visual noise and can silently stringify `None` into `"None"` or `undefined` into `"undefined"`.

```python
# SLOP
def normalize_slug(slug: str) -> str:
    return str(slug).strip().lower()
```

```python
# CLEAN
def normalize_slug(slug: str) -> str:
    return slug.strip().lower()
```

```ts
// SLOP
function formatLabel(name: string): string {
  return String(name).trim()
}
```

```ts
// CLEAN
function formatLabel(name: string): string {
  return name.trim()
}
```

- **Why it slips through:** Completely valid and harmless on non-null strings, until an optional value turns into `"undefined"`.
- **Detection:** Inspect `String(...)` / `str(...)` / `Boolean(...)` calls where the operand is already statically typed as that exact type.
- **Remediation:** Trust the validated type; validate once at the system boundary.

---

## SLOP-014 · Duplicate Exported Types & Shadow DTOs

Declares the same TypeScript interface or Pydantic model in multiple files instead of importing the single authoritative definition (e.g., hand-rolling DTO types that already exist in `frontend/src/api/schema.ts`).

```ts
// SLOP — hand-duplicated in a page component instead of importing from api/client.ts
interface BeatSheetItem {
  id: string
  text: string
  status: string
}
```

```ts
// CLEAN
import type { SceneBeat } from '../api/client'
```

- **Why it slips through:** Both copies match on day one and silently drift on the first schema evolution.
- **Detection:** Compare exported `type`/`interface` names and shapes across `frontend/src/` and `backend/api/v1/`.
- **Remediation:** Export each contract from one canonical module (or derive from OpenAPI `components['schemas']`) and import everywhere else.

---

## SLOP-015 · Untyped `dict[str, Any]` Transport Payloads

Accepts raw `dict[str, Any]` in HTTP endpoints or MCP tool handlers and pulls keys with `.get(...)` instead of declaring a strict Pydantic request model (`extra="forbid"`, explicit bounds, enums).

```python
# SLOP
async def handle_tool(args: dict[str, Any]) -> dict[str, Any]:
    limit = int(args.get("limit", 20))
    status = args.get("status")
    ...
```

```python
# CLEAN
class ListArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: int = Field(default=20, ge=1, le=200)
    status: ItemStatus | None = None
```

- **Why it slips through:** Works for valid inputs; silently ignores misspelled keys (`"summary"` vs `"text"`) and crashes on bad types (`limit="abc"`, `NaN`).
- **Detection:** Endpoint or MCP handler parameters annotated `dict[str, Any]` or unvalidated `Request.json()`.
- **Remediation:** Validate every external boundary once with a strict Pydantic model (`extra="forbid"`, finite-float checks, length bounds).

---

## SLOP-016 · Enum-vs-String Confusion (`.value` on `str` or Missing Enum Validation)

Mixes `StrEnum` members and raw string literals inconsistently, causing `AttributeError: 'str' object has no attribute 'value'` or failed equality comparisons (`d.decision == "approve"` when enum value is `"approved"`).

```python
# SLOP
if decision.decision == "approve":  # DecisionKind.APPROVED.value is "approved" — always False!
    ...
return {"authority": item.authority.value}  # item.authority is already str — AttributeError!
```

```python
# CLEAN
if decision.decision is OperationDecisionKind.APPROVED:
    ...
return {"authority": item.authority}
```

- **Why it slips through:** Passes on empty lists or untyped `Any` service containers.
- **Detection:** Type all service returns concretely (eliminating `SLOP-009`) and compare enum members by enum type rather than raw string guesses.
- **Remediation:** Use enum constants directly for comparisons and remove `Any` annotations so `mypy` catches every `.value` misuse statically.
