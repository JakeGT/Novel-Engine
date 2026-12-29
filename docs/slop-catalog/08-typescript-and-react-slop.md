# 08 — TypeScript & React Slop

AI agents produce React components that render correctly on the initial mount but break on route changes, branch switches, fast edits, slow networks, or error responses.

---

## SLOP-054 · `useEffect` to Sync Props/Query Data Into Local State

Mirrors server data or props into `useState` via `useEffect` instead of deriving values during render or holding a nullable "dirty draft" overlay. Causes extra render flashes, stale data on navigation, and clobbered user edits.

```tsx
// SLOP
const [beats, setBeats] = useState<SceneBeat[]>([])
useEffect(() => {
  if (sheetQuery.data) setBeats(sheetQuery.data.beats)
}, [sheetQuery.data]) // wipes user edits whenever React Query refetches!
```

```tsx
// CLEAN — derive from server data unless the user has an active local draft
const [draft, setDraft] = useState<SceneBeat[] | null>(null)
const beats = draft ?? sheetQuery.data?.beats ?? []
```

- **Why it slips through:** Works in single-render tests that never trigger background refetches.
- **Detection:** Audit `useEffect` calls containing `set*` calls whose dependencies are props or `query.data`.
- **Remediation:** Compute derived state directly during render, use `useMemo` only for expensive derivations, or key the component when resetting state on entity/branch switch.

---

## SLOP-055 · Dishonest `useEffect` Dependency Arrays (`[]` / `eslint-disable react-hooks/exhaustive-deps`)

Empties or suppresses the dependency array to silence a re-render loop instead of fixing the unstable callback or data flow — causing stale closures that ignore route/filter/scope changes.

```tsx
// SLOP
useEffect(() => {
  loadScene(planId)
  // eslint-disable-next-line react-hooks/exhaustive-deps
}, []) // switching scenes keeps showing the first scene!
```

```tsx
// CLEAN — use React Query keyed by scope + planId, or list all true dependencies
const sceneQuery = useQuery({
  queryKey: scopedKey(scope, 'scene', planId),
  queryFn: () => api.getScene(scope, planId),
})
```

- **Why it slips through:** Component tests that mount once with one `planId` never catch the stale closure.
- **Detection:** `rg "exhaustive-deps" frontend/src/`; ESLint `react-hooks/exhaustive-deps`.
- **Remediation:** Include all dependencies, move data fetching into TanStack Query, or stabilize callbacks legitimately.

---

## SLOP-056 · Stale React State Across Workspace / Project / Branch Switches

Keeps component-local state (`useState` forms, selected tabs, open drawers) alive when switching projects or What-If branches because React reuses the mounted route component instance.

```tsx
// SLOP — switching What-If branch retains previous branch's unsaved form state
<Outlet />
```

```tsx
// CLEAN — key the outlet by full workspace + project + branch scope
<Outlet key={`${scope.workspaceId}:${scope.projectId}:${scope.branchId ?? 'main'}`} />
```

- **Why it slips through:** Tests usually render a single fixed project/branch context.
- **Detection:** Verify route boundaries and scoped forms reset when `scope` changes.
- **Remediation:** Key scoped subtrees by identity or derive form state from scoped query data.

---

## SLOP-057 · Leaked Browser Resources (Object URLs, Event Listeners, Timers, Streams)

Calls `URL.createObjectURL`, `setInterval`, `setTimeout`, `addEventListener`, or `EventSource` without cleanup on unmount or `try`/`finally` error paths.

```ts
// SLOP — leaks blob memory on click/error, or revokes synchronously before download starts
const url = URL.createObjectURL(blob)
a.href = url
a.click()
URL.revokeObjectURL(url) // can break download in Safari/Firefox; skipped if click throws
```

```ts
// CLEAN
const url = URL.createObjectURL(blob)
try {
  a.href = url
  a.download = filename
  a.click()
} finally {
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}
```

- **Why it slips through:** jsdom doesn't enforce real browser download timing or memory leaks.
- **Detection:** `rg "createObjectURL|addEventListener|setInterval|setTimeout|new EventSource" frontend/src/`.
- **Remediation:** Pair every allocation/subscription with `try`/`finally` or a `useEffect` cleanup return.

---

## SLOP-058 · React Query Key Drift & Missing Cache Invalidations

Uses hand-typed string query keys that don't match across components (`['research', id]` vs `['research-settings', id]`), or forgets to invalidate sibling queries after mutations — leaving stale UI until full page reload.

```tsx
// SLOP — invalidates wrong key; sibling panels stay stale
const save = useMutation({
  mutationFn: () => api.setResearchSettings(scope, { enabled: true }),
  onSuccess: () => client.invalidateQueries({ queryKey: ['research-enabled'] }), // wrong key!
})
```

```tsx
// CLEAN — use scopedKey(scope, ...) matching the exact reader queryKey
onSuccess: () => client.invalidateQueries({ queryKey: scopedKey(scope, 'research-settings') })
```

- **Why it slips through:** Isolated single-component tests mock the refetch or don't render sibling views.
- **Detection:** Cross-reference every `queryKey:` and `invalidateQueries` string across `frontend/src/`.
- **Remediation:** Standardize on `scopedKey(scope, ...)` with consistent resource names and invalidate all affected views on mutation success.

---

## SLOP-059 · Array Index as React `key` on Reorderable or Filterable Lists

Uses `key={index}` on editable/reorderable items (like beats, excerpts, or form rows), causing React to attach the wrong DOM focus and input state to items after reordering or deletion.

```tsx
// SLOP — deleting row 0 shifts row 1's state into row 0's DOM node
{beats.map((beat, idx) => (
  <BeatRow key={idx} beat={beat} />
))}
```

```tsx
// CLEAN — stable domain ID
{beats.map((beat) => (
  <BeatRow key={beat.id} beat={beat} />
))}
```

- **Why it slips through:** Static display lists render identically; only delete/reorder interactions corrupt inputs.
- **Detection:** `rg "key=\{(i|idx|index)\}" frontend/src/`.
- **Remediation:** Use stable record IDs (or generate monotonic client IDs on creation).

---

## SLOP-060 · Raw `fetch()` Bypassing Central Auth, Retry & `ApiError` Client

Calls browser `fetch()` directly in a component or ad-hoc helper instead of going through `frontend/src/api/client.ts`, dropping `credentials: 'include'`, CSRF/session refresh, 401 hold-and-retry, and `application/problem+json` parsing.

```ts
// SLOP — misses 401 re-auth hold and returns raw status text instead of ProblemDetails
const res = await fetch(`/api/v1/projects/${id}/manuscript/export`)
if (!res.ok) throw new Error('Export failed')
```

```ts
// CLEAN — route through the shared request/blob helper in frontend/src/api/client.ts
```

- **Why it slips through:** Works in local dev where auth cookies never expire.
- **Detection:** `rg "\bfetch\(" frontend/src/` (outside `api/client.ts` and test files).
- **Remediation:** Route every API request (including binary downloads and SSE streams) through `frontend/src/api/client.ts`.

---

## SLOP-061 · Non-Null Assertions (`!`) & Unsafe Runtime Parsing of Server JSON

Uses TypeScript postfix `!` (`items.find(...)!.name`) or trusts loosely typed `Record<string, unknown>` payloads without checking structure, crashing with `TypeError: Cannot read properties of undefined` when optional fields are missing.

```ts
// SLOP
const takeaway = run.takeaway as BetaTakeaway
return takeaway.missed_reveals.map(...) // crashes if run.takeaway is {} or malformed!
```

```ts
// CLEAN — narrow with an explicit runtime guard
const takeaway = parseTakeaway(run.takeaway)
return takeaway ? takeaway.missed_reveals.map(...) : []
```

- **Why it slips through:** Mock fixtures always populate every optional key.
- **Detection:** `rg "!\." frontend/src/` and audit casts on `Record<string, unknown>` fields.
- **Remediation:** Handle `undefined` explicitly and validate untyped JSON blobs with small pure parser guards.
