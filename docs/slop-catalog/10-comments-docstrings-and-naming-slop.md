# 10 — Comments, Docstrings & Naming Slop

LLMs are trained to be verbose, chatty, and explanatory. In code, that bias produces comments that narrate obvious syntax line-by-line, record conversation history inside source files, or name every variable `data`/`result`/`item`/`helper`.

---

## SLOP-068 · Narrative / Step-by-Step Comments Restating Obvious Syntax

Comments that translate the next line of code back into English word-for-word, doubling reading length with zero additional information.

```python
# SLOP
# Initialize empty list for active entities
active_entities = []
# Loop through each entity
for entity in entities:
    # Check if the entity is active
    if entity.lifecycle is Lifecycle.ACTIVE:
        # Append entity to active list
        active_entities.append(entity)
```

```python
# CLEAN — code speaks for itself; reserve comments for non-obvious invariants ("why")
active_entities = [e for e in entities if e.lifecycle is Lifecycle.ACTIVE]
```

- **Why it slips through:** Looks "well documented" during superficial review.
- **Detection:** Scan for short `# Initialize ...`, `# Loop through ...`, `# Return the ...`, `# Check if ...`, `// Set ...` comments immediately above trivial statements.
- **Remediation:** Delete comments that only repeat what the code literally does; keep comments explaining *why*, invariants, edge cases, or ADR references.

---

## SLOP-069 · Conversational / Meta Changelog Comments

Comments that talk about the PR, the chat prompt, or a bug fix rather than describing the code's enduring invariant ("Fixed bug where...", "Per user request...", "Previously this returned...", "Added in Step 3", "No longer needed").

```python
# SLOP
# Fixed bug where previously this called list_notes with wrong kwargs (audit finding #14)
notes = await research.list_notes(scope, ws, prj, limit=200)
```

```python
# CLEAN — state the invariant, not the git commit narrative
notes = await research.list_notes(scope, ws, prj, limit=200)
```

- **Why it slips through:** Feels helpful to the author during the PR turn, then rots into baffling archaeology months later.
- **Detection:** Regex scan for `previously|per user|as requested|fixed bug|was crashing|no longer needed|step \d+|phase \d+ fix` in inline comments.
- **Remediation:** Put change history in commit messages and PR descriptions; keep source comments timeless.

---

## SLOP-070 · Decorative Banner Dividers & Redundant Boilerplate Docstrings

Sprawling `# ================` ASCII banners or docstrings that mechanically echo every parameter name (`Args: project_id: The project ID.`) without stating units, constraints, or failure modes.

```python
# SLOP
# ============================================================================
# HELPER FUNCTIONS
# ============================================================================

def get_dossier(dossier_id: str) -> Dossier:
    """Get a dossier.

    Args:
        dossier_id: The dossier ID.

    Returns:
        The dossier.
    """
```

```python
# CLEAN — concise docstring stating non-obvious contract or omitted on obvious private helpers
def get_dossier(dossier_id: str) -> Dossier:
    """Load a dossier by ID or raise NotFoundError if absent from the current project."""
```

- **Why it slips through:** Mirrors auto-generated docstring templates.
- **Detection:** Scan for `={10,}` / `-{10,}` ASCII comment dividers and docstrings that restate the function/parameter name verbatim.
- **Remediation:** Keep docstrings concise, truthful, and focused on invariants and error behavior.

---

## SLOP-071 · Generic, Information-Free Naming (`data`, `result`, `info`, `item`, `temp`, `helper`, `manager`, `utils`)

Names variables, parameters, and modules with vague filler words that force readers to trace back 30 lines to learn what type or domain object is in hand.

```ts
// SLOP
const data = await fetchInfo(id)
const result = processData(data)
return handleResult(result)
```

```ts
// CLEAN
const dossier = await api.getWorldDossier(scope, dossierId)
const seededPlaces = selectAcceptedPlaces(dossier)
return renderDistrictMap(seededPlaces)
```

- **Why it slips through:** Perfectly idiomatic syntax; quietly raises cognitive load across every function.
- **Detection:** Audit parameters/locals named `data`, `res`, `result`, `info`, `obj`, `val`, `temp`, `stuff`, `handler`, `helper` where a concrete domain noun exists (`dossier`, `proposal`, `scene`, `samples`).
- **Remediation:** Rename to the exact domain noun or action verb.

---

## SLOP-072 · Stale / Contradictory Comments & Docstrings After Edits

An agent edits code (e.g., changes a limit from 50 to 200, switches from sync to async, or deletes a file) without updating the comment, docstring, or plan reference sitting two lines away.

```python
# SLOP — comment says 50 while code enforces 200
# Return up to 50 recent notes
notes = await store.list_notes(ws, prj, limit=200)
```

```python
# CLEAN — remove redundant constant restatement, or ensure comment matches reality
notes = await store.list_notes(ws, prj, limit=200)
```

- **Why it slips through:** Compilers never verify prose comments against code.
- **Detection:** Check docstrings and comments whenever modifying behavior, limits, file paths, or error conditions.
- **Remediation:** Update or delete stale comments in the same edit that changes the code.

---

## SLOP-073 · Inconsistent Naming Conventions Across Sibling Symbols

Mixes `snake_case` and `camelCase`, `plan_id` vs `scene_id` vs `sceneId`, or `get_*` vs `fetch_*` vs `load_*` inconsistently within the same layer because different turns generated sibling modules independently.

```python
# SLOP — inconsistent terminology across adjacent endpoints in the same API router
@router.get("/beat-sheet/{plan_id}")
@router.put("/voices/{entity_id}")
@router.post("/polish/{sceneId}")  # mixed camelCase in Python path param!
```

```python
# CLEAN — consistent snake_case path/query params matching the rest of /api/v1
@router.get("/plan/{plan_id}/studio/beat-sheet")
@router.put("/entities/{entity_id}/voice")
@router.post("/plan/{plan_id}/studio/polish-voices")
```

- **Why it slips through:** FastAPI and TypeScript both accept either spelling.
- **Detection:** Audit path params, DTO field names, and service method verbs across sibling modules.
- **Remediation:** Match the repository's established naming convention in the surrounding module.
