# 04 — Dead Code & Agent Leftovers

When a coding agent tries an approach, pivots mid-turn, or finishes debugging, it frequently leaves behind unreferenced helpers, unused imports/exports, debug statements, placeholder stubs, and impossible branches.

---

## SLOP-023 · Unused Imports, Variables & Duplicate Imports

Imports left over from an abandoned draft or added speculatively "just in case," plus duplicate imports of the same module in one file.

```python
# SLOP
import os
import re
from pathlib import Path  # unused
from backend.domain.errors import NotFoundError
from backend.domain.errors import ValidationError  # duplicate module import
```

```python
# CLEAN
import os
import re
from backend.domain.errors import NotFoundError, ValidationError
```

- **Why it slips through:** Valid runtime code; occasionally missed if lint isn't run after a manual edit.
- **Detection:** Ruff `F401`/`F811`/`F841`, ESLint `@typescript-eslint/no-unused-vars`, and `scripts/ci/slop_scan.py`.
- **Remediation:** Delete unused symbols and merge duplicate imports.

---

## SLOP-024 · Dead Helpers, Dead Files & Unused Exports

Functions, classes, CSS selectors, or exported symbols left behind after a refactor that zero production callers or routes reference.

```ts
// SLOP — leftover from an earlier iteration; imported nowhere
export function formatLegacyChapterTitle(index: number, title: string): string {
  return `Chapter ${index + 1}: ${title}`
}
```

```ts
// CLEAN — delete it; git history retains old approaches
```

- **Why it slips through:** Exported symbols evade file-local unused-variable checks (`eslint`/`ruff` only flag unused locals, not unused module exports).
- **Detection:** Whole-repo reference scan for top-level Python `def`/`class` and TypeScript `export` symbols with zero callers outside their own definition file.
- **Remediation:** Delete dead code aggressively. Never keep unused helpers "in case we need them later."

---

## SLOP-025 · Unreachable Code & Constant Conditions

Statements placed after `return`/`raise`/`break`/`continue`, or `if True:` / `if False:` / `if (false)` guards left from debugging or broken refactors.

```python
# SLOP
if False:
    legacy_sync_index(project_id)

def score(n: int) -> int:
    return max(0, n)
    logger.debug("scored %d", n)  # unreachable
```

```python
# CLEAN
def score(n: int) -> int:
    return max(0, n)
```

- **Why it slips through:** Never executed, so runtime tests never complain.
- **Detection:** Python AST unreachable-statement & constant-`If`/`While` check; `mypy --warn-unreachable`; TypeScript `allowUnreachableCode: false`.
- **Remediation:** Delete unreachable statements and constant-false branches; unwrap constant-true branches.

---

## SLOP-026 · Debug `print()` / `console.log()` Leftovers

Tracing output left behind in application or library modules after the agent inspected runtime behavior — often leaking story content, tokens, or PII into stdout/browser devtools.

```python
# SLOP
print("DEBUG mcp payload:", params)
```

```ts
// SLOP
console.log('render state', dossier, results)
```

```python
# CLEAN — delete, or use structured redacted logging without story text/secrets
logger.debug("mcp.dispatch", extra={"method": method})
```

- **Why it slips through:** `print()` and `console.log()` are syntactically valid and pass unit tests.
- **Detection:** Ruff `T201`, ESLint `no-console`, and `scripts/ci/slop_scan.py` (excluding intentional CLI entrypoints like `backend/devtools/` and `connector/`).
- **Remediation:** Delete debug statements; use the structured, redacted logger where operational telemetry is genuinely needed.

---

## SLOP-027 · Empty Functions & `NotImplementedError` Stubs in Shipped Code

Placeholder bodies (`pass`, `...`, `return None`, `raise NotImplementedError`, `() => {}`) generated to satisfy a compiler or interface signature and never completed.

```python
# SLOP — shipped in a concrete service instead of an abstract Protocol
async def export_audio(self, project_id: str) -> bytes:
    raise NotImplementedError("TODO: implement audio export")
```

```python
# CLEAN — don't ship unimplemented public endpoints/methods; omit until implemented
```

- **Why it slips through:** Compiles cleanly and passes typechecking; fails only when a user hits that code path.
- **Detection:** Python AST check for `NotImplementedError` or empty bodies outside `Protocol`/`ABC`/abstract methods; TS empty function bodies outside explicit no-op callbacks.
- **Remediation:** Either implement the behavior with tests or remove the unbuilt stub entirely.

---

## SLOP-028 · Orphan `TODO` / `FIXME` / `XXX` / `HACK` Placeholders

Unowned placeholders dropped in code instead of finishing the edge case or filing a tracked plan item.

```python
# SLOP
# TODO: handle pagination properly later
# FIXME: validate permissions here
```

```python
# CLEAN — enforce permissions and pagination now, or track deferred work in plan/10-backlog.md
```

- **Why it slips through:** Comments never break builds.
- **Detection:** Regex scan for `TODO|FIXME|XXX|HACK|PLACEHOLDER` across production code.
- **Remediation:** Fix security/correctness TODOs immediately; move genuinely deferred roadmap items to `plan/10-backlog.md` and remove inline orphan comments.

---

## SLOP-029 · Commented-Out Code Blocks

Old implementations left commented out "for reference" after a rewrite, cluttering diffs and confusing future searches and coding agents.

```ts
// SLOP
// const oldMap = items.reduce((acc, item) => {
//   acc[item.id] = item
//   return acc
// }, {})
const byId = new Map(items.map((item) => [item.id, item]))
```

```ts
// CLEAN
const byId = new Map(items.map((item) => [item.id, item]))
```

- **Why it slips through:** Treated as ordinary comments by compilers and linters.
- **Detection:** Heuristic scan for consecutive comment lines containing code syntax (`=`, `return`, `import`, `{`, `}`, `def `, `const `).
- **Remediation:** Delete commented-out code; Git is the version history.

---

## SLOP-030 · Stale Feature Flags & Compatibility Shims for Removed Paths

Dead branching for deprecated routes, removed settings, or old schema shapes that no longer exist in the repository.

```python
# SLOP — legacy alias was already removed, yet shim lingers
if path.startswith("/api/legacy/"):
    return redirect_legacy(path)
```

```python
# CLEAN — remove dead compatibility paths once deprecated endpoints are retired
```

- **Why it slips through:** Untested branches stay silently green forever.
- **Detection:** Audit references to removed endpoints, retired settings, or one-off migration shims.
- **Remediation:** Delete retired shims and keep only documented, actively supported compatibility contracts (such as Archive format back-compat or stateless MCP JSON-RPC).
