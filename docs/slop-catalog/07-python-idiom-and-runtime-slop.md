# 07 — Python Idiom & Runtime Slop

These patterns are valid Python that frequently pass unit tests on tiny 2-item fixtures while causing subtle shared-state bugs, event-loop stalls, quadratic slowdowns, or N+1 query cascades in production.

---

## SLOP-045 · Mutable Default Arguments (`=[]`, `={}`, `=set()`)

Python evaluates default parameter values once at function definition time, so every call that omits the parameter mutates the same shared list/dict/set.

```python
# SLOP
def collect_tags(name: str, tags: list[str] = []) -> list[str]:
    tags.append(name)
    return tags
```

```python
# CLEAN
def collect_tags(name: str, tags: list[str] | None = None) -> list[str]:
    result = [] if tags is None else list(tags)
    result.append(name)
    return result
```

- **Why it slips through:** Single-call unit tests never observe cross-call state bleed.
- **Detection:** Ruff `B006` / Python AST default-value check.
- **Remediation:** Default to `None` (or immutable `tuple` / `frozenset`) and initialize inside the function body.

---

## SLOP-046 · C-Style `for i in range(len(items)):` Loops

Unidiomatic index iteration where direct iteration or `enumerate()` is clearer, shorter, and less error-prone (*SlopCodeBench*).

```python
# SLOP
for i in range(len(beats)):
    labels.append(f"{i + 1}. {beats[i].text}")
```

```python
# CLEAN
labels = [f"{i}. {beat.text}" for i, beat in enumerate(beats, start=1)]
```

- **Why it slips through:** Functionally identical; adds visual ceremony.
- **Detection:** Python AST check for `For(iter=Call(func=Name('range'), args=[Call(func=Name('len'))]))`.
- **Remediation:** Iterate directly (`for item in items:`) or use `enumerate(items)` / `zip(...)`.

---

## SLOP-047 · Chained `dict.get(k, {}).get(...)` Swallowing Schema Gaps

Chains `.get(key, {})` defaults across nested untyped dicts so malformed payloads silently turn into `""` or `None` instead of failing loudly at the boundary (*SlopCodeBench*).

```python
# SLOP
city = payload.get("location", {}).get("address", {}).get("city", "")
```

```python
# CLEAN — parse once at the boundary with a typed Pydantic model or TypedDict
parsed = LocationPayload.model_validate(payload)
city = parsed.location.address.city
```

- **Why it slips through:** Avoids `KeyError` during quick tests while hiding API schema breaks (`{"location": null}` still crashes with `AttributeError: 'NoneType' object has no attribute 'get'`).
- **Detection:** Python AST detector for `.get(..., {}).get(...)` chains.
- **Remediation:** Validate external JSON once into a typed model (or write an explicit helper that handles `None` safely when parsing third-party loosely typed JSON like Nominatim/Overpass).

---

## SLOP-048 · Blocking Synchronous I/O or CPU Loops Inside `async def`

Calls synchronous `requests`, `urllib.request`, `socket.getaddrinfo`, `time.sleep`, `open()` on large files, or heavy `python-docx`/ZIP/image building directly on the `asyncio` event loop, stalling every concurrent request and SSE stream.

```python
# SLOP — freezes the entire FastAPI event loop
async def resolve_host(hostname: str) -> list[str]:
    infos = socket.getaddrinfo(hostname, None)  # blocking DNS!
    time.sleep(1.0)                             # blocking sleep!
    return [i[4][0] for i in infos]
```

```python
# CLEAN
async def resolve_host(hostname: str) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(hostname, None)
    await asyncio.sleep(1.0)
    return [str(i[4][0]) for i in infos]
```

- **Why it slips through:** Single-client unit tests never observe event-loop starvation.
- **Detection:** Python AST check inside `AsyncFunctionDef` for `time.sleep`, `socket.getaddrinfo`, `requests.*`, `urllib.request.*`, `subprocess.run`.
- **Remediation:** Use async primitives (`asyncio.sleep`, `loop.getaddrinfo`, `httpx.AsyncClient`) or offload blocking CPU/library calls via `asyncio.to_thread(...)`.

---

## SLOP-049 · N+1 Database / Store Queries Inside Loops

Iterates over N scenes, entities, or comments and issues 1–3 separate `await store.get_*` queries per item instead of one batched `IN (...)` query.

```python
# SLOP — 1 + 2N round trips for a 100-scene manuscript
for scene in scenes:
    version = await sources.latest_version(ws, prj, scene.source_id)
    comments = await comment_store.list_for(ws, prj, scene.id)
```

```python
# CLEAN — 2 batched round trips regardless of book length
versions = await sources.latest_versions_for(ws, prj, [s.source_id for s in scenes])
comments = await comment_store.list_for_targets(ws, prj, [s.id for s in scenes])
```

- **Why it slips through:** In-memory test doubles execute in microseconds; only real PostgreSQL latency exposes the 200-query waterfall.
- **Detection:** Python AST heuristic flagging `await self._*` calls inside `for` loops over collections.
- **Remediation:** Add batched `*_for(ids)` store loaders using SQL `WHERE id = ANY(:ids)` / `IN (...)` and index lookup maps in memory.

---

## SLOP-050 · Unbounded In-Memory Caches, Session Maps, or Buffers

Stores entries in a process-global `dict` or `list` with no max size, no TTL eviction, and no per-tenant quota — creating memory leaks and cross-tenant DoS vectors.

```python
# SLOP — grows without bound forever
_SESSIONS: dict[str, Session] = {}
```

```python
# CLEAN — enforce TTL, per-key cap, and global cap
MAX_SESSIONS = 512
MAX_SESSIONS_PER_KEY = 8
```

- **Why it slips through:** Tests create 1–3 items and exit.
- **Detection:** Audit module-level and container-level `dict`/`list`/`set` stores for size bounds and expiry logic.
- **Remediation:** Enforce explicit max capacity, per-principal quotas, and TTL pruning (or persist in PostgreSQL).

---

## SLOP-051 · Quadratic String Concatenation or Membership Scans in Loops

Rebuilds strings with `out += chunk` in tight loops or performs `if x in large_list:` inside an outer loop ($O(n^2)$) instead of `"".join(...)` and `set` lookup ($O(n)$).

```python
# SLOP — O(n^2) duplicate check over large beat/entity lists
seen = []
for item in items:
    if item.id not in seen:
        seen.append(item.id)
```

```python
# CLEAN — O(n)
seen: set[str] = set()
for item in items:
    if item.id not in seen:
        seen.add(item.id)
```

- **Why it slips through:** Instant on 5-item test inputs; stalls on 10,000-item imports or manuscripts.
- **Detection:** Audit loop-local `in list` checks and repeated `+=` string accumulation.
- **Remediation:** Use `set` / `dict` for membership and `"".join(parts)` for string assembly.

---

## SLOP-052 · Non-Finite Floats (`NaN`/`Inf`) & Naive Datetimes

Accepts `float("nan")` or `float("inf")` into numeric domain fields (breaking JSON serialization and coordinate math), or calls `datetime.now()` / `datetime.utcnow()` without UTC timezone awareness.

```python
# SLOP
created_at = datetime.now()            # naive local time
x: float                               # accepts NaN / Inf!
```

```python
# CLEAN
from backend.domain.identity import utcnow
created_at = utcnow()                  # timezone-aware UTC
x: float = Field(allow_inf_nan=False)  # or math.isfinite(x) guard
```

- **Why it slips through:** `json.dumps` in Python emits non-standard `NaN` by default unless `allow_nan=False`, crashing strict JSON/JS parsers.
- **Detection:** `rg "datetime\.now\(\)|datetime\.utcnow\(\)" backend/`; audit float domain fields for `math.isfinite` / Pydantic `allow_inf_nan=False`.
- **Remediation:** Always use timezone-aware UTC (`utcnow()`) and reject non-finite floats at boundaries.

---

## SLOP-053 · Late-Binding Closures Inside Loops

Captures a loop variable by reference inside a `lambda` or inner `def` (e.g., `re.sub(pat, lambda _: value, text)` or deferred callbacks), causing every closure to read the final iteration's value.

```python
# SLOP
funcs = [lambda: i for i in range(3)]  # all return 2!
```

```python
# CLEAN
def _const(value: str) -> Callable[[re.Match[str]], str]:
    return lambda _: value
```

- **Why it slips through:** Single-element loop fixtures hide the bug completely.
- **Detection:** Ruff `B023`.
- **Remediation:** Bind loop values as default arguments (`lambda _m, v=value: v`) or extract a small factory helper.
