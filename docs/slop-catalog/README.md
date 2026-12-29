# AI Slop Code Catalog

This directory is Novel Engine's complete reference taxonomy of **AI slop code** — code that looks plausible, formats cleanly, and often passes happy-path tests while silently degrading correctness, security, performance, test reliability, or architectural coherence.

Every pattern below carries a stable ID (`SLOP-001`–`SLOP-084`), concrete **Slop** vs. **Clean** examples, why models generate it, how it slips past standard linters, how to detect it deterministically, and how to remediate it.

## What makes code "slop"?

Slop is defined by **properties of the code**, not by who typed it. Humans write the same anti-patterns; coding agents simply emit them at industrial volume because they optimize locally for "make this prompt compile and pass" without full repository memory or operational scar tissue.

Key empirical signals from 2025–2026 software engineering studies:

- **Duplication & declining reuse:** Code-block duplication surged (+81%) while refactoring/moved lines declined (-70%) and cross-file reuse dropped (-35%) as AI-assisted commits favored adding new copies over consolidating existing utilities (*GitClear, The Maintainability Gap, 2026*).
- **Structural erosion & verbosity:** Across iterative checkpoints, agent-written code becomes ~2.3× more verbose and ~2.0× more structurally eroded than human-maintained repositories (*SlopCodeBench, arXiv:2603.24755, 2026*).
- **Error masking & silent failure:** Catch-and-ignore / fallback-masking patterns rose sharply (+47%), turning loud failures into subtle data corruption.
- **Hollow test coverage:** High line coverage masks tautological assertions, mocked subjects, and implementation-mirroring tests that pass even on broken code (*SpecStory / ISTQB test-smell research, 2026*).
- **Security & supply-chain risk:** Hallucinated dependencies invite **slopsquatting**, and plausible-looking handlers routinely omit object-level authorization, input sanitization, or SSRF defenses.

## Complete Directory Index

| File | Category | Pattern IDs | Focus |
| --- | --- | --- | --- |
| [01-error-handling-and-silent-failures.md](01-error-handling-and-silent-failures.md) | Error Handling & Silent Failures | `SLOP-001`–`SLOP-008` | Swallowed exceptions, broad catches, hidden fallbacks, fake success, redundant try/catch |
| [02-type-safety-and-linter-evasion.md](02-type-safety-and-linter-evasion.md) | Type Safety & Linter Evasion | `SLOP-009`–`SLOP-016` | `Any` laundering, `as any` / `as unknown as`, unexplained ignores, `getattr` duct tape, duplicate types |
| [03-duplication-and-reinvention.md](03-duplication-and-reinvention.md) | Duplication & Reinvention | `SLOP-017`–`SLOP-022` | Copy-paste blocks, duplicate helpers, reinventing stdlib/repo utilities, divergent sibling logic |
| [04-dead-code-and-agent-leftovers.md](04-dead-code-and-agent-leftovers.md) | Dead Code & Agent Leftovers | `SLOP-023`–`SLOP-030` | Unused imports/exports/helpers, unreachable code, constant conditions, debug prints, orphan TODOs, stubs |
| [05-structural-bloat-and-overabstraction.md](05-structural-bloat-and-overabstraction.md) | Structural Bloat & Over-Abstraction | `SLOP-031`–`SLOP-038` | Thin wrappers, single-impl Strategy/Factory, speculative flags, god functions/files, dispatch ladders |
| [06-architectural-drift-and-boundaries.md](06-architectural-drift-and-boundaries.md) | Architectural Drift & Boundaries | `SLOP-039`–`SLOP-044` | Layer leaks, bypassing review/commit gates, scope leaks, import-time side effects, inconsistent conventions |
| [07-python-idiom-and-runtime-slop.md](07-python-idiom-and-runtime-slop.md) | Python Idiom & Runtime Slop | `SLOP-045`–`SLOP-053` | Mutable defaults, `range(len())`, chained `dict.get`, sync I/O in `async`, N+1 queries, unbounded caches |
| [08-typescript-and-react-slop.md](08-typescript-and-react-slop.md) | TypeScript & React Slop | `SLOP-054`–`SLOP-061` | `useEffect` state sync & wrong deps, stale closures, uncleaned resources, index keys, React Query drift |
| [09-css-ui-and-accessibility-slop.md](09-css-ui-and-accessibility-slop.md) | CSS, UI & Accessibility Slop | `SLOP-062`–`SLOP-067` | Inline style soup, hardcoded colors bypassing tokens, generic AI visual clichés, `<div onClick>`, internal jargon |
| [10-comments-docstrings-and-naming-slop.md](10-comments-docstrings-and-naming-slop.md) | Comments, Docstrings & Naming | `SLOP-068`–`SLOP-073` | Narrative/trivial comments, conversational meta-comments, redundant docstrings, generic names, stale comments |
| [11-security-and-dependency-slop.md](11-security-and-dependency-slop.md) | Security & Dependency Slop | `SLOP-074`–`SLOP-079` | Slopsquatting/duplicate deps, injection, unsafe HTML/URLs, missing object auth, hardcoded IDs/URLs, weak checks |
| [12-test-and-verification-slop.md](12-test-and-verification-slop.md) | Test & Verification Slop | `SLOP-080`–`SLOP-084` | Tautological tests, vacuous assertions, mocked subjects, happy-path/empty-fixture only, flaky timers & test tampering |

## Remediation Workflow

When auditing or cleaning code against this catalog, execute in strict order from safest deletion to deepest consolidation:

1. **Lock behavior first:** Run the narrowest existing tests (or add characterization tests) before refactoring.
2. **Delete dead code & leftovers** (`04`, `10`): Remove unused symbols, debug traces, unreachable code, and noise/meta comments.
3. **Eliminate silent failures & type lies** (`01`, `02`, `11`): Replace broad catches, hidden fallbacks, `Any`/`as any` casts, and unsafe boundaries with explicit typed contracts.
4. **Consolidate duplication & flatten bloat** (`03`, `05`, `06`): Collapse duplicate helpers, inline thin pass-through wrappers, replace dispatch ladders with tables, and restore layer boundaries.
5. **Fix runtime, React & UI smells** (`07`, `08`, `09`): Eliminate N+1 queries, blocking async calls, `useEffect` misuse, inline style soup, and accessibility gaps.
6. **Strengthen tests** (`12`): Replace vacuous/tautological assertions with independent behavioral oracles and non-empty fixtures.

## Automated Detection

Run the repository's deterministic slop scanner alongside standard quality gates:

```bash
make slop-scan                                  # hard CI gates (part of make check)
uv run --locked python -m scripts.ci.slop_scan --audit  # hard + advisory report
```

Standard static checks (`make check`, `make frontend-lint`, `make frontend-typecheck`) catch syntax, formatting, and declared type errors; `scripts/ci/slop_scan.py` complements them with AST and pattern checks for valid, lint-clean code that still exhibits AI slop patterns.

### CI-Enforced Hard Rules (`make slop-scan`)

| Rule ID | Scope | Enforced invariant |
| --- | --- | --- |
| `SLOP-001` | Python | No bare `except:` clauses |
| `SLOP-002` | Python | No silent `except Exception: pass` error swallowing |
| `SLOP-005` | Python | No redundant try/except handlers that only rethrow |
| `SLOP-010` | TS/TSX | No `as any` assertions in production frontend code |
| `SLOP-011` | Python & TS/TSX | No bare `# type: ignore`, bare `# noqa`, `@ts-ignore`, or `@ts-nocheck` |
| `SLOP-025` | Python | No unreachable statements (including nested blocks) or constant `if True:`/`if False:` |
| `SLOP-026` | Python & TS/TSX | No `print()` in non-CLI Python or `console.log`/`console.debug` in production TS/TSX |
| `SLOP-045` | Python | No mutable default arguments (`[]`, `{}`, `set()`) |
| `SLOP-046` | Python | No C-style `for i in range(len(...))` loops |
| `SLOP-047` | Python | No chained `dict.get(..., {}).get(...)` schema-gap masking |
| `SLOP-048` | Python | No blocking `time.sleep`, `socket.getaddrinfo`, `requests.*`, `httpx.*`, `urllib.request.urlopen`, or `subprocess.*` directly inside `async def` |
| `SLOP-052` | Python | No naive `datetime.utcnow()`, `datetime.now()`, or `datetime.today()` |
| `SLOP-060` | TS/TSX | No direct `fetch()` / `window.fetch()` outside `frontend/src/api/client.ts` and `frontend/src/lib/reauth.ts` |
| `SLOP-062` | TS/TSX | No static inline `style={{...}}` literals (dynamic computed values like progress widths remain allowed) |
| `SLOP-063` | CSS & TS/TSX | No undefined `var(--token)` references without a fallback |
| `SLOP-069` | Python & TS/TSX | No conversational/changelog meta-comments |
| `SLOP-075` | Python & TS/TSX | No `eval`, `exec`, `pickle.load(s)`, `os.system`/`os.popen`, `dangerouslySetInnerHTML`, `new Function`, or `.innerHTML =` |
| `SLOP-078` | TS/TSX | No hardcoded `confirmed_tokens: <N>` bypassing spend confirmation |
| `SLOP-080` | Python tests | No tautological assertions (`assert True`, `assert not False`, `assert x == x`, `assert x is x`, `assert 1 == 1`) |
| `SLOP-081` | Python tests | Every `test_*` function must assert or verify an exception (directly or via an asserting helper) |
| `SLOP-083` | Python tests | No `time.sleep()` directly inside `test_*` functions |
