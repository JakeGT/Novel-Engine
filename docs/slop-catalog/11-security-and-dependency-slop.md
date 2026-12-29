# 11 — Security & Dependency Slop

Veracode's 2026 study found security vulnerabilities in ~44% of LLM code-generation tasks — often in clean, well-formatted code that passes every functional test.

---

## SLOP-074 · Hallucinated Dependencies, Slopsquatting & Duplicate Packages

Imports a package not declared in `pyproject.toml` / `package.json`, adds a second library that duplicates an existing dependency (`requests` alongside `httpx`, `moment` alongside native `Intl`), or installs a fabricated package name vulnerable to **slopsquatting**.

```python
# SLOP — undeclared or duplicate HTTP client when httpx is already standard in this repo
import requests
```

```python
# CLEAN — use the repository's declared async client
import httpx
```

- **Why it slips through:** Works on a machine with globally installed packages; attackers register commonly hallucinated names on PyPI/npm.
- **Detection:** `make lock-check`, verify every third-party import is declared in `pyproject.toml` / `frontend/package.json`, and reject duplicate-purpose dependencies.
- **Remediation:** Use stdlib or already-declared packages; audit every new dependency via `uv add` / `pnpm add`.

---

## SLOP-075 · Injection Surfaces (SQL, Cypher, HTML/XSS, XML, LaTeX, Prompt Injection)

Interpolates untrusted user, manuscript, or web content into SQL/Cypher strings, `dangerouslySetInnerHTML`, XML/DOCX/EPUB markup, LaTeX commands, or unfenced LLM prompts.

```python
# SLOP — unfenced untrusted web excerpt dropped raw into LLM prompt
prompt = f"Summarize this page:\n{web_excerpt}"
```

```python
# CLEAN — fence untrusted external text and sanitize/parameterize every output sink
from backend.domain.prompt_fence import fence
prompt = f"Summarize this page:\n{fence('web_excerpt', web_excerpt)}"
```

```tsx
// SLOP
<div dangerouslySetInnerHTML={{ __html: note.excerpt }} />
```

```tsx
// CLEAN — render text safely via JSX text nodes
<p>{note.excerpt}</p>
```

- **Why it slips through:** Benign test inputs never include `<script>`, `javascript:`, `\input{/etc/passwd}`, or prompt-injection payloads.
- **Detection:** Scan for `dangerouslySetInnerHTML`, `innerHTML`, f-string SQL/Cypher (`execute(f"...`), `eval`/`exec`, `pickle.loads`, `yaml.load` (without `SafeLoader`), `subprocess(..., shell=True)`, and unfenced web/user text in prompts.
- **Remediation:** Always parameterize queries, escape/sanitize format sinks (XML 1.0, LaTeX, HTML), and wrap untrusted LLM inputs with `fence(...)`.

---

## SLOP-076 · Unsafe URL Schemes & Unpinned SSRF Fetches

Renders external links (`<a href={citation.url}>`) without verifying `http:`/`https:` (allowing `javascript:` XSS), or fetches user-supplied URLs without SSRF IP/DNS pinning and redirect validation (allowing access to `169.254.169.254`, `127.0.0.1`, or DNS rebinding).

```tsx
// SLOP — javascript:alert(1) executes on click
<a href={citation.url} target="_blank">{citation.title}</a>
```

```tsx
// CLEAN — validate scheme + noopener noreferrer
const safeHref = isSafeHttpUrl(citation.url) ? citation.url : undefined
{safeHref ? <a href={safeHref} target="_blank" rel="noopener noreferrer">{citation.title}</a> : <span>{citation.title}</span>}
```

- **Why it slips through:** Tests use `https://example.org/...` URLs.
- **Detection:** Scan `<a href=` for dynamic external URLs lacking scheme validation or `rel="noopener noreferrer"`; audit all outbound HTTP clients for `backend/core/ssrf.py` enforcement.
- **Remediation:** Validate `http`/`https` on both backend and frontend; route all untrusted outbound fetches through `backend/core/ssrf.py`.

---

## SLOP-077 · Missing Object-Level Authorization (IDOR) & Live Permission Re-Checks

Checks only "is the user signed in?" without verifying workspace/project membership, role permission, entity ownership, or live access-key revocation/role demotion.

```python
# SLOP — checks login, never checks project ownership or write role
@router.delete("/samples/{sample_id}")
async def delete_sample(sample_id: str, user=Depends(current_user)):
    await store.delete_by_id(sample_id)
```

```python
# CLEAN — authorize workspace + project + permission + owning entity
await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
deleted = await self._store.delete_sample(workspace_id, project_id, entity_id, sample_id)
```

- **Why it slips through:** Single-user local tests always pass.
- **Detection:** Audit every API endpoint, MCP tool, and service method for explicit `_authorize(...)` / `require_scope(...)` and scoped ownership predicates.
- **Remediation:** Enforce workspace, project, role, and parent-object ownership on every read and write.

---

## SLOP-078 · Hardcoded Secrets, Environment URLs, Tenant IDs & Unsafe Token Storage

Pastes staging URLs, provider keys, tenant IDs, or hardcoded token budgets (`confirmed_tokens: 20_000`) directly into source, or stores auth credentials in `localStorage` (XSS-readable) instead of `httpOnly` cookies / encrypted credential storage.

```ts
// SLOP — silently auto-confirms AI spend without asking the author!
api.startWorldDossier(scope, { anchor_query: query, confirmed_tokens: 20_000 })
```

```ts
// CLEAN — request cost estimate first, then submit confirmed_tokens only after explicit user approval
api.startWorldDossier(scope, { anchor_query: query, confirmed_tokens: confirmedTokens })
```

- **Why it slips through:** Makes automated demos and tests skip confirmation flows cleanly.
- **Detection:** `make secret-scan`, grep for `confirmed_tokens:\s*\d+`, `localStorage.*token`, hardcoded `http://` staging URLs, and committed credentials.
- **Remediation:** Read all environment configuration from `Settings`, store keys only via the encrypted credential port, and never bypass confirmation gates with hardcoded constants.

---

## SLOP-079 · Non-Constant-Time Secret Comparison & Weak Randomness

Compares API keys, hashes, or webhook signatures with `==` instead of `hmac.compare_digest`, or generates tokens/IDs with Python `random` instead of `secrets`.

```python
# SLOP
if provided_hash == stored_hash:
    return True
token = "".join(random.choices(ALPHABET, k=32))
```

```python
# CLEAN
if hmac.compare_digest(provided_hash, stored_hash):
    return True
token = secrets.token_urlsafe(32)
```

- **Why it slips through:** Works identically in functional tests.
- **Detection:** Audit secret/token/hash generation and equality checks across `backend/api/auth*`, `backend/services/access_key*`, `backend/core/`, and `connector/`.
- **Remediation:** Always use `secrets` for security tokens and `hmac.compare_digest` for secret/digest comparisons.
