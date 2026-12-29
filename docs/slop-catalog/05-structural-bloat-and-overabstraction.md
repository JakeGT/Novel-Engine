# 05 — Structural Bloat & Over-Abstraction

Agents frequently apply textbook enterprise patterns to 10-line problems, or bolt branch after branch onto an existing function across iterative turns (*SlopCodeBench* calls this **structural erosion**). Each individual change looks tidy, yet the cumulative module becomes twice as big and twice as hard to follow.

---

## SLOP-031 · Thin Pass-Through Wrapper Functions

A function or class method that exists solely to forward the same arguments to another function without adding validation, logging, error mapping, or abstraction value.

```python
# SLOP
def get_project_entities(repo: CanonRepo, ws: str, prj: str) -> list[Entity]:
    return repo.list_entities(ws, prj)
```

```python
# CLEAN — call repo.list_entities(ws, prj) directly
```

- **Why it slips through:** Looks modular; inflates call stacks and forces readers to jump through pointless layers.
- **Detection:** Python AST check for single-statement `return other_fn(same_args)` wrappers; TS single-expression pass-through functions.
- **Remediation:** Inline the direct call unless the wrapper enforces an invariant, adapts a port interface, or isolates an external dependency.

---

## SLOP-032 · Speculative Single-Implementation Strategy / Factory / ABC Bloat

Invents an abstract base class, strategy interface, registry, and factory when the codebase has only one concrete implementation and no real extension seam.

```ts
// SLOP
interface ExportFormatter { format(doc: Manuscript): string }
class MarkdownExportFormatter implements ExportFormatter { format(doc: Manuscript) { ... } }
class ExportFormatterFactory {
  static create(kind: 'markdown'): ExportFormatter {
    return new MarkdownExportFormatter()
  }
}
```

```ts
// CLEAN — write a plain function; extract a registry only when multiple implementations exist
export function exportMarkdown(doc: Manuscript): string { ... }
```

- **Why it slips through:** Mirrors "Clean Code / GoF" training examples, so reviewers hesitate to push back.
- **Detection:** Count concrete implementations of every `ABC`/`Protocol`/`interface` and `*Factory`/`*Strategy` class.
- **Remediation:** Replace one-implementation hierarchies with direct functions or dataclasses. Keep `Protocol` ports only at genuine hexagonal boundaries (e.g., `backend/ports.py`).

---

## SLOP-033 · Speculative Configuration & Unused Parameter Knobs

Adds boolean flags, optional config hooks, or `**kwargs` bags "for future flexibility" that every caller passes at the default value.

```python
# SLOP — strict, preserve_order, and max_retries are never passed non-default by any caller
def compile_beats(
    beats: list[Beat],
    *,
    strict: bool = False,
    preserve_order: bool = True,
    deduplicate: bool = True,
) -> list[Beat]:
    ...
```

```python
# CLEAN — only accept parameters that real callers actually vary
def compile_beats(beats: list[Beat]) -> list[Beat]:
    ...
```

- **Why it slips through:** Untested flag combinations add dead branching and cognitive overhead.
- **Detection:** Search callers of functions with 5+ parameters or boolean flags to find flags always left at default.
- **Remediation:** Remove speculative parameters and their unused branches (YAGNI).

---

## SLOP-034 · Oversized God Functions & Monolithic Files

A 200+ line function or 1,000+ line file combining parsing, validation, orchestration, prompt building, persistence, and serialization in one block (like an unsplit 1,988-line MCP handler file or an 800-line React page).

```python
# SLOP — single 250-line function handling auth, HTTP parsing, prompt building, AI call, DB writes, and response mapping
async def run_everything(request):
    ...  # 250 lines
```

```python
# CLEAN — separate transport validation, domain assembly, persistence, and focused collaborators
```

- **Why it slips through:** Grew incrementally across 5–10 agent turns, each adding 30 lines to the nearest file instead of splitting cleanly.
- **Detection:** File line-count (>600 LOC) and function line-count (>80 LOC) + cyclomatic complexity (>15) thresholds in `scripts/ci/slop_scan.py`.
- **Remediation:** Split along natural domain seams (e.g., `world_research_assembly.py` + `world_research_seeding.py`; `mcp_tools_{read,studio,jobs,admin}.py`; subcomponents under `frontend/src/components/<feature>/`).

---

## SLOP-035 · Deep Nesting ("Arrow Code") Instead of Guard Clauses / Early Returns

Stacks 4–6 levels of `if`/`for`/`try` indentation where inverting conditions with early `return`/`continue`/`raise` makes the happy path flat and linear.

```python
# SLOP
def summarize(scene: Scene | None) -> str:
    if scene is not None:
        if scene.text:
            if len(scene.text.strip()) > 0:
                return scene.text.strip()[:200]
    return ""
```

```python
# CLEAN
def summarize(scene: Scene | None) -> str:
    if scene is None or not scene.text:
        return ""
    return scene.text.strip()[:200]
```

- **Why it slips through:** Functionally equivalent; silently inflates cognitive complexity.
- **Detection:** AST maximum nesting depth (>4 levels inside a function).
- **Remediation:** Invert preconditions into flat guard clauses at the top of the function or loop.

---

## SLOP-036 · Repetitive `if`/`elif` String Dispatch Ladders

Four or more `if`/`elif` branches testing the same variable against string or enum literals instead of a dispatch dictionary or `match` statement (*SlopCodeBench* top Python verbosity smell).

```python
# SLOP
if fmt == "markdown":
    return export_markdown(doc)
elif fmt == "docx":
    return export_docx(doc)
elif fmt == "epub":
    return export_epub(doc)
elif fmt == "latex":
    return export_latex(doc)
else:
    raise ValidationError(f"Unsupported format: {fmt}")
```

```python
# CLEAN
_EXPORTERS: dict[ExportFormat, Callable[[CompiledManuscript], bytes]] = {
    "markdown": export_markdown,
    "docx": export_docx,
    "epub": export_epub,
    "latex": export_latex,
}
exporter = _EXPORTERS.get(fmt)
if exporter is None:
    raise ValidationError(f"Unsupported format: {fmt}")
return exporter(doc)
```

- **Why it slips through:** Cleanly formatted and easy to append one more `elif` to on every ticket.
- **Detection:** Python AST detector for `If` chains with 4+ branches comparing the same target to constants.
- **Remediation:** Replace with a typed lookup dict or structural `match`.

---

## SLOP-037 · `isinstance` Type-Dispatch Ladders

Four or more `if`/`elif isinstance(obj, ...)` branches switching on concrete types instead of a typed registry, polymorphism, or `functools.singledispatch` (*SlopCodeBench*).

```python
# SLOP
if isinstance(op, CreateEntityOp):
    return describe_create(op)
elif isinstance(op, UpdateEntityOp):
    return describe_update(op)
elif isinstance(op, RetireEntityOp):
    return describe_retire(op)
elif isinstance(op, AssertFactOp):
    return describe_fact(op)
```

```python
# CLEAN — dispatch map keyed by op.op / type, or @singledispatch
_DESCRIBE = {
    CreateEntityOp: describe_create,
    UpdateEntityOp: describe_update,
    RetireEntityOp: describe_retire,
    AssertFactOp: describe_fact,
}
```

- **Why it slips through:** Works until a new union variant is added and quietly falls into the `else` branch.
- **Detection:** Python AST detector for `If` chains with 4+ `isinstance(x, ...)` tests on the same variable.
- **Remediation:** Use a dict keyed by type/discriminator or `match` with `assert_never` exhaustiveness checking.

---

## SLOP-038 · Verbose Boolean & Collection Ceremony

Writing `if cond: return True else: return False`, `len(items) > 0`, `x == True`, or multi-line loops building lists/dicts that collapse into a single clear expression or comprehension.

```python
# SLOP
def has_open_items(items: list[Item]) -> bool:
    result = []
    for item in items:
        if item.is_open == True:
            result.append(item)
    if len(result) > 0:
        return True
    else:
        return False
```

```python
# CLEAN
def has_open_items(items: list[Item]) -> bool:
    return any(item.is_open for item in items)
```

- **Why it slips through:** Valid, readable-looking, yet 3× longer than necessary.
- **Detection:** Ruff `SIM` rules (`SIM103`, `SIM108`, `SIM110`, `E712`).
- **Remediation:** Return boolean expressions directly and use `any()`, `all()`, and concise comprehensions.
