# ADR-029: Hybrid per-role model routing, custom OpenAI-compatible endpoints, thinking controls, and optional hosted safety

- **Status:** Accepted
- **Date:** 2026-12-19
- **Builds on:** ADR-009, ADR-010, ADR-017, ADR-022, ADR-025, ADR-027, ADR-028

## Context

Novel Engine's AI workload is heavily asymmetric: only one prompt (`scene-draft`) writes long-form prose, while more than forty prompts perform structured JSON extraction, continuity checking, subagent bundle audits, finding falsification, tool-calling agent turns, summaries, and picture verification. Sending every task to a single workspace model forces an unnecessary trade-off between literary prose quality (e.g., Kimi K3.1 Pro, GLM-5.3, or a dedicated prose fine-tune) and low-cost high-throughput reasoning/extraction (e.g., DeepSeek V4.1 Flash or GLM-5.3 Flash).

In addition:

1. Authors writing adult, dark, or morally complex fiction increasingly use third-party zero-data-retention (ZDR) OpenAI-compatible gateways or self-hosted endpoints serving open-weight or abliterated models that are not in the built-in seven-provider table.
2. Reasoning-capable open models (DeepSeek V4.1 Flash, GLM-5.3, Qwen) may emit `<think>...</think>` blocks inside `message.content` and default to high reasoning effort, which can break JSON extraction, leak reasoning traces into prose drafts, and burn through per-job token limits.
3. On a hosted multi-tenant deployment (`novel-engine.jaketalling.com`), allowing BYOK/abliterated models and user-uploaded images creates operator legal and infrastructure exposure for hard illegal categories (such as CSAM/CSAE, non-consensual intimate imagery, and actionable self-harm/violence) that cannot be delegated to an abliterated model—while self-hosted single-user installations should remain completely unopinionated and free of content filtering.

## Decision

### 1. Five-role cascading model routing

Every prompt in `backend/domain/prompts.py` declares one of five task roles (`ModelRole`):

| Role | Responsibility |
| --- | --- |
| `draft` | Long-form scene prose generation (`scene-draft`) |
| `agent` | Multi-turn tool-calling agent harness (`inline-comment-assist`, `what-if-sandbox-agent`, agentic studio drafting) |
| `check` | Continuity/POV/world/voice checks, subagent bundle audits, finding falsification, correction plans, instruction plans, rule drafting |
| `extract` | High-volume structured extraction, read-back, summaries, plan cards, interview Q&A, LoRA captioning |
| `vision` | Picture descriptions, visual continuity checks against prose and generated drafts |

Routing resolves in order, with every override optional:

1. **Project role override** (`project_ai_role_routes`) — allows per-story routing (e.g., an adult/dark project using a different endpoint than a mainstream project).
2. **Workspace role override** (`workspace_ai_role_routes`) — applies to every project in the workspace unless overridden.
3. **Workspace default** (`workspace_ai_settings`) in hosted mode, or **self-hosted environment role override** (`AI_MODEL_DRAFT`, `AI_MODEL_AGENT`, `AI_MODEL_CHECK`, `AI_MODEL_EXTRACT`, `AI_MODEL_VISION`) falling back to `AI_MODEL` in local mode.

Each role route independently chooses a `(provider, model, reasoning_effort)` tuple and may freely mix built-in providers, workspace custom endpoints (`custom:<id>`), and a connected local computer (`my_computer`). Project role overrides are workspace-scoped operational preferences and are not exported in portable project archives.

### 2. Multiple named custom OpenAI-compatible endpoints

Workspaces may register multiple named custom OpenAI-compatible endpoints (`workspace_ai_endpoints`), addressed as `custom:<id>`.

- In **hosted mode**, `base_url` is validated with `backend.core.ssrf.validate_outbound_url(allow_http=False, allow_private=False)` (HTTPS only; loopback, RFC1918, link-local, CGNAT, and metadata hosts are rejected).
- In **local/self-hosted mode**, HTTP and private/loopback addresses are permitted so authors can point directly to local vLLM, SGLang, Ollama, or LM Studio servers.
- Optional API keys are envelope-encrypted under `CREDENTIAL_KEK` using the same KEK/DEK scheme as provider credentials and research keys, redacted from all responses/logs, covered by `backend.devtools.rekey`, and purged on workspace deletion.
- Each custom endpoint records `structured_mode` (`schema` or `prompted`), `supports_images`, and `supports_streaming` so `OpenAIGateway` and `SendPreviewService` negotiate capabilities honestly.

### 3. Thinking-tag stripping and per-role reasoning effort

- `OpenAIGateway` always strips `<think>...</think>` blocks from model text across `_prompted` (before JSON extraction), `generate_text` (both whole-answer and incremental streaming via `ThinkStreamFilter`, ticking `on_text("")` while suppressing thinking chunks), and `generate_tool_turn` (`reply`).
- Each role route carries an optional `reasoning_effort` (`default`, `none`, `low`, `medium`, `high`), defaulting to `default` (send nothing extra). When explicitly set, `OpenAIGateway` sends `reasoning_effort` and retries once without it if the upstream rejects the parameter with a 400/422 error.

### 4. Optional hosted 18+/AUP gate and pluggable `ContentSafetyPort`

- **Self-hosted local mode** runs with `NoopContentSafety` and no AUP gate by default.
- **Hosted AUP gate** (opt-in via `HOSTED_AUP_REQUIRED=true`, versioned by `HOSTED_AUP_VERSION`): records per-user acceptance in `user_aup_acceptances`. When required and not yet accepted, hosted AI calls and media uploads fail with HTTP `403` (`code="aup_acceptance_required"`), while reads, manual editing, exports, and deletion always remain available.
- **Pluggable `ContentSafetyPort`**:
  - Default `NoopContentSafety` allows all requests.
  - Optional `HttpModerationContentSafety` (`CONTENT_SAFETY_MODE=openai_moderation`) calls an operator-configured OpenAI-compatible moderation endpoint (e.g., `omni-moderation-latest` or a self-hosted guard server) before hosted AI calls and/or image uploads.
  - Only **hard illegal red-line categories** (`sexual/minors`, `self-harm/intent`, `self-harm/instructions`, `illicit/violent`) are blocked. Consensual adult sexual/erotic fiction (`sexual`) is explicitly **not** blocked.
  - Failure behavior is configurable (`CONTENT_SAFETY_FAIL_MODE` and `CONTENT_SAFETY_MEDIA_FAIL_MODE`), defaulting to `closed` (HTTP `503` when safety is explicitly enabled and the endpoint is unreachable).
  - Privacy rule: never log story text, prompts, or image bytes in safety logs; record only safe metadata (surface, outcome, category names, duration, workspace/project IDs).

## Consequences

- Authors get frontier-quality prose on `scene-draft` while routing high-volume checks, subagent audits, and extraction to fast, low-cost, cache-friendly models (and can route NSFW/dark projects to ZDR/abliterated custom endpoints without breaking continuity checks).
- Single-model workspaces require zero configuration changes; role overrides and custom endpoints are revealed progressively on the Assistant and Project pages.
- Hosted operators gain an enforceable 18+/AUP record and an optional hard-red-line safety boundary without imposing censorship on self-hosted installations.
