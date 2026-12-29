# 03 — Duplication & Reinvention

Because coding agents operate within a limited context window and optimize for completing the immediate prompt, they strongly favor **writing a fresh copy** over searching for and reusing an existing module. GitClear's 2026 study measured an 81% rise in duplicated code blocks and a 35% drop in cross-file reuse.

---

## SLOP-017 · Duplicated Utility Helpers Across Modules

Re-implementing identical small helpers (`_utcnow`, `_slugify`, `_clamp`, `_pluralize`, `_words`, `_formatDate`, `_stripMarks`) in every new feature file instead of importing the repository's canonical helper.

```python
# SLOP — redefined in 4 different services
def _word_count(text: str) -> int:
    return len(text.split())
```

```python
# CLEAN — import the shared domain helper
from backend.domain.manuscript import count_words
```

- **Why it slips through:** Each copy is 3–10 lines and looks clean in isolation.
- **Detection:** Search for repeated private helper definitions (`def _...`, `function format...`, `function clamp...`) with identical names or bodies across files.
- **Remediation:** Consolidate into one domain/lib module and import across all callers.

---

## SLOP-018 · Copy-Pasted Workflow Blocks Across Sibling Services

Repeating the same 20–50 line orchestration sequence (e.g., loading reading-order scenes + latest text versions, or running AI spend confirmation + usage recording) across multiple services, so bug fixes applied to one copy never reach the others.

```python
# SLOP — repeated in pacing_service.py, revision_inbox.py, manuscript_service.py, beta_reader_service.py
items = await self._plan.items(scope, ws, prj)
scenes = [i for i in items if i.kind is PlanKind.SCENE]
for scene in scenes:
    text = await self._sources.latest_for_plan(...)
```

```python
# CLEAN — one shared batch-loading collaborator
from backend.services.story_scenes import load_story_scenes
scenes = await load_story_scenes(self._plan, self._sources, scope, ws, prj)
```

- **Why it slips through:** Each service passes its own unit tests independently.
- **Detection:** Compare sibling services and API routers for repeated multi-line structural blocks.
- **Remediation:** Extract a single focused collaborator and migrate all callers (and delete the duplicated copies).

---

## SLOP-019 · Duplicate API Client Methods / Endpoints

Adding a second frontend API wrapper or backend helper that calls the exact same endpoint under a slightly different name because the agent didn't check whether `client.ts` already had one.

```ts
// SLOP — two functions hitting the exact same route in frontend/src/api/client.ts
getResearchSettings: (scope: Scope) => get(scope, '/research/settings'),
getProjectResearchEnabled: (scope: Scope) => get(scope, '/research/settings'),
```

```ts
// CLEAN — one canonical client method and one shared React Query key
getResearchSettings: (scope: Scope) => get<ResearchSettings>(scope, '/research/settings'),
```

- **Why it slips through:** Both work; React Query caches them under different keys so toggling one fails to update the other.
- **Detection:** Audit `frontend/src/api/client.ts` for duplicate URL paths and audit `useQuery` keys for inconsistent names for the same resource.
- **Remediation:** Delete the duplicate method and standardize on one query key.

---

## SLOP-020 · Reinventing Standard Library or Existing Dependency Utilities

Writing custom XML escapers, URL parsers, date math, CSV splitters, or UUID generators by hand when Python's standard library or an already-installed package handles every edge case safely.

```python
# SLOP
def escape_xml(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    # misses quotes, control characters, and CDATA edge cases
```

```python
# CLEAN
from xml.sax.saxutils import escape as xml_escape
```

- **Why it slips through:** Works on ASCII happy-path test strings.
- **Detection:** Review hand-written parsers, escapers, slugifiers, base64/URL/date helpers for stdlib equivalents (`urllib.parse`, `html`, `xml.sax.saxutils`, `pathlib`, `ipaddress`, `itertools`).
- **Remediation:** Replace with the battle-tested stdlib or project utility, adding edge-case handling only where stdlib explicitly lacks it (e.g., XML 1.0 control-char stripping).

---

## SLOP-021 · Divergent Copy-Pasted Branches Inside One Function

Duplicating a 30-line block across `if`/`else` branches where only one parameter or label differs — creating hidden drift when one branch gets fixed and the other doesn't.

```python
# SLOP
if target_kind and target_id:
    threads = await svc.list_threads(scope, ws, prj, target_kind=target_kind, target_id=target_id)
    items = [{"id": t.comment.id, "body": t.comment.body, ...} for t in threads]
else:
    rows = await svc.list_project_comments(scope, ws, prj)
    items = [{"id": c.id, "body": c.body, ...} for c in rows]
```

```python
# CLEAN — unify into one path parameterized by optional filters
threads = await svc.list_project_comments(
    scope, ws, prj, target_kind=target_kind, target_id=target_id, status=status
)
items = [_serialize_thread(t) for t in threads]
```

- **Why it slips through:** Only the branch hit by tests is verified; the duplicate branch often rots into a runtime crash.
- **Detection:** Inspect `if`/`else` blocks with near-identical bodies or serialization dicts.
- **Remediation:** Parameterize the single code path or extract one serializer helper.

---

## SLOP-022 · Copy-Paste JSX / CSS Boilerplate Instead of Shared Components

Repeating identical modal headers, error/empty states, confirmation bars, or form field markup across pages instead of reusing the project's shared UI primitives (`<Field>`, `<ErrorNotice>`, `<EmptyState>`, `<ReadOnlyNotice>`, `<Badge>`).

```tsx
// SLOP
{error && (
  <div style={{ color: '#b91c1c', padding: '0.75rem', border: '1px solid #fecaca' }}>
    {(error as Error).message}
  </div>
)}
```

```tsx
// CLEAN
{error ? <ErrorNotice error={error} title="Could not save changes" /> : null}
```

- **Why it slips through:** Visually similar at a glance, but drops ARIA `role="alert"`, dark-mode tokens, and consistent plain-language error formatting.
- **Detection:** Search `frontend/src/` for inline error/empty `<div>` blocks instead of shared `components/ui.tsx` primitives.
- **Remediation:** Replace with the shared UI component and design tokens.
