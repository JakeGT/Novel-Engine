# 01 — Error Handling & Silent Failures

AI coding agents strongly optimize against crashing in demos and tests. When asked to make code "robust," models routinely wrap fragile operations in wide `try`/`except` or `try`/`catch` blocks that hide real defects, turn outages into empty data, or discard causal context.

---

## SLOP-001 · Bare `except:` (Python)

Catches `BaseException` — including `KeyboardInterrupt`, `SystemExit`, and `asyncio.CancelledError` — preventing graceful shutdown and task cancellation.

```python
# SLOP
try:
    value = parse_header(raw)
except:
    value = None
```

```python
# CLEAN
try:
    value = parse_header(raw)
except ValueError:
    value = None
```

- **Why it slips through:** Valid Python syntax; rarely triggered in short unit tests.
- **Detection:** Ruff `E722` / Python AST `ExceptHandler(type=None)`.
- **Remediation:** Always name the narrowest expected exception type(s).

---

## SLOP-002 · Swallowed Exception (`except Exception: pass` / `catch {}`)

Catches every runtime failure and discards it with zero logging, propagation, or recovery. `TypeError`, `AttributeError`, schema drift, and database outages disappear silently.

```python
# SLOP
try:
    await research.save_note(scope, ws, prj, note)
except Exception:
    pass
```

```python
# CLEAN
try:
    await research.save_note(scope, ws, prj, note)
except ConflictError:
    logger.debug("research.note_duplicate", extra={"url": note.url})
```

```ts
// SLOP
try {
  localStorage.setItem(key, JSON.stringify(draft))
} catch {}
```

```ts
// CLEAN — document the exact browser constraint and narrow the failure mode
try {
  localStorage.setItem(key, JSON.stringify(draft))
} catch (err) {
  // QuotaExceededError or SecurityError in private browsing: keep in-memory draft and warn.
  if (err instanceof DOMException && (err.name === 'QuotaExceededError' || err.name === 'SecurityError')) {
    setStorageWarning('Local backup unavailable in this browser session.')
  } else {
    throw err
  }
}
```

- **Why it slips through:** Happy-path tests never raise; even broken calls (wrong kwargs!) look "green."
- **Detection:** Python AST `ExceptHandler` with `Exception` whose body is only `pass`/`...`/`return None`; TS `catch` blocks with empty bodies.
- **Remediation:** Catch only the specific recoverable failure, log unexpected errors with structured context, or rethrow.

---

## SLOP-003 · Hidden Fallback Returning Plausible-Looking Empty Data

Turns an infrastructure outage, permission denial, or programmer error into `[]`, `{}`, `0`, `""`, or `False` so the caller cannot distinguish "legitimately empty" from "broken."

```python
# SLOP
async def load_voice_samples(entity_id: str) -> list[VoiceSample]:
    try:
        return await store.list_samples(entity_id)
    except Exception:
        return []
```

```python
# CLEAN
async def load_voice_samples(entity_id: str) -> list[VoiceSample]:
    return await store.list_samples(entity_id)
```

```ts
// SLOP
async function fetchInvoices(id: string): Promise<Invoice[]> {
  try {
    return await api.getInvoices(id)
  } catch {
    return []
  }
}
```

```ts
// CLEAN — let React Query / caller surface error state separately from empty state
async function fetchInvoices(id: string): Promise<Invoice[]> {
  return api.getInvoices(id)
}
```

- **Why it slips through:** UI renders a neat empty state instead of crashing, masking backend 500s.
- **Detection:** `except Exception:` / `catch` whose body returns a literal (`[]`, `{}`, `""`, `0`, `False`, `None`) without re-raising or surfacing an error signal.
- **Remediation:** Let callers distinguish empty data from error states; only return a default for a narrow, documented non-error condition (e.g., `FileNotFoundError` for optional config).

---

## SLOP-004 · Silent Recovery (Catch-Log-Continue Without Cause)

Logs a generic string message while dropping the caught exception object/traceback, then continues executing as if the action succeeded.

```ts
// SLOP
try {
  await api.saveBeatSheet(scope, planId, payload)
} catch {
  console.error('Failed to save beat sheet')
}
setStatus('Saved')
```

```ts
// CLEAN
try {
  await api.saveBeatSheet(scope, planId, payload)
  setStatus('Saved')
} catch (err) {
  setError(err instanceof Error ? err : new Error(String(err)))
}
```

- **Why it slips through:** Looks like "error handling" during visual scan.
- **Detection:** `catch (e)` where `e` is unused or `console.error("...")` omits the error object and execution falls through to success state.
- **Remediation:** Pass the caught error (`exc_info=True` in Python, `err` in TS) and abort the success path.

---

## SLOP-005 · Redundant `try`/`except` That Only Rethrows

Adds indentation and false assurance while changing nothing about error propagation.

```python
# SLOP
async def get_project(project_id: str) -> Project:
    try:
        return await repo.get(project_id)
    except Exception:
        raise
```

```python
# CLEAN
async def get_project(project_id: str) -> Project:
    return await repo.get(project_id)
```

- **Why it slips through:** Passes every linter unless specifically flagged (Ruff `TRY203`/`TRY302`).
- **Detection:** `ExceptHandler` whose body is a single bare `raise` (Python) or `catch (e) { throw e }` (TS).
- **Remediation:** Delete the wrapper unless it adds context (`raise DomainError(...) from exc`), metrics, or cleanup.

---

## SLOP-006 · Exception Chaining Lost (`raise NewError(...)` Without `from`)

Replaces the original exception with a domain error while discarding `__cause__`, destroying stack traces in production logs.

```python
# SLOP
try:
    data = json.loads(raw)
except json.JSONDecodeError:
    raise ValidationError("Invalid JSON payload.")
```

```python
# CLEAN
try:
    data = json.loads(raw)
except json.JSONDecodeError as exc:
    raise ValidationError("Invalid JSON payload.") from exc
```

- **Why it slips through:** Tests only check the outer exception type/message.
- **Detection:** Ruff `B904` / Python AST `Raise(cause=None)` inside `ExceptHandler`.
- **Remediation:** Always use `raise ... from exc` (or `from None` only when deliberately concealing sensitive internal detail).

---

## SLOP-007 · Fake Success / Error-String-As-Value

Returns `{ "ok": true }` or an error string inside a normal return value when an operation fails, forcing callers to guess whether the result succeeded.

```python
# SLOP
async def delete_sample(sample_id: str) -> dict[str, Any]:
    sample = await store.get(sample_id)
    if sample is None:
        return {"deleted": True, "warning": "not found"}
    await store.delete(sample_id)
    return {"deleted": True}
```

```python
# CLEAN
async def delete_sample(sample_id: str) -> None:
    deleted = await store.delete(sample_id)
    if not deleted:
        raise NotFoundError(f"Voice sample {sample_id!r} was not found.")
```

- **Why it slips through:** Returns HTTP 200 and JSON matching the happy shape.
- **Detection:** Inspect service methods that swallow `None`/not-found and return `ok: True` or `{"error": ...}` instead of raising domain errors (`NotFoundError`, `ValidationError`, `ForbiddenError`).
- **Remediation:** Raise typed domain errors mapped to `application/problem+json` at the transport boundary.

---

## SLOP-008 · Unchecked UI Async / Polling Errors

Frontend queries, mutations, or polling loops that never render `error` state or keep polling forever after HTTP 4xx/5xx failures.

```tsx
// SLOP
const query = useQuery({
  queryKey: ['dossier', id],
  queryFn: () => api.getDossier(scope, id),
  refetchInterval: (q) => (q.state.data?.status === 'running' ? 2000 : false),
})
// Never checks query.isError; keeps polling forever on 404/500!
```

```tsx
// CLEAN
const query = useQuery({
  queryKey: ['dossier', id],
  queryFn: () => api.getDossier(scope, id),
  refetchInterval: (q) => {
    if (q.state.status === 'error') return false
    return q.state.data?.status === 'running' ? 2000 : false
  },
})
if (query.isError) return <ErrorNotice error={query.error} title="Could not load dossier" />
```

- **Why it slips through:** Happy-path component tests mock 200 responses only.
- **Detection:** Audit `useQuery` / `useMutation` calls for missing `isError`/`error` rendering and `refetchInterval` callbacks that omit error checks.
- **Remediation:** Stop polling on error and surface every failed query/mutation through `ErrorNotice`.
