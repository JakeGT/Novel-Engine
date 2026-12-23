# Novel Engine implementation plan

This directory is the maintained planning source for Novel Engine. It turns the original concept in `architecture.md` into an implementable product and engineering programme.

## How to use this plan

Read in this order:

1. [Product and scope](01-product-and-scope.md) — who the product serves and what the first release must do.
2. [Target architecture](02-target-architecture.md) — system boundaries, control flow, and architectural constraints.
3. [Domain and temporal model](03-domain-and-temporal-model.md) — canon, beliefs, events, branches, and provenance.
4. [AI and retrieval](04-ai-and-retrieval.md) — context assembly, generation, extraction, validation, and evaluations.
5. [Storage and integrity](05-storage-and-integrity.md) — persistence responsibilities, migrations, and recovery.
6. [API and frontend](06-api-and-frontend.md) — product surfaces and contracts.
7. [Security and operations](07-security-and-operations.md) — privacy, observability, jobs, and deployment.
8. [Testing strategy](08-testing-and-quality.md) — test pyramid and quality gates.
9. [Delivery roadmap](09-delivery-roadmap.md) — ordered phases with exit criteria.
10. [Backlog](10-backlog.md) — implementable epics and stories.
11. [Decisions and questions](11-decisions-and-questions.md) — provisional choices that require owner confirmation.
12. [Current gap analysis](12-current-gap-analysis.md) — how the prototype maps to the target and where refactoring starts.
13. [Consistency system](13-consistency-system.md) — deterministic, incremental, and model-assisted continuity validation.
14. [Distribution and invite-only hosting](14-saas-platform.md) — Authentik OIDC identity, invitations, tenancy, self-hosting, provider keys, and packaging. The legacy filename is retained for stable links.
15. [Prose editor and memory](15-prose-editor-and-memory.md) — canonical manuscript versions, editing, external integrations, and prose retrieval.
16. [OpenCodeReview adaptation](16-open-code-review-adaptation.md) — deterministic review bundles and bounded agents for long-form prose.
17. [Multimodal context and media memory](17-multimodal-context.md) — assets, cross-modal retrieval, capability-aware model context, and media consistency.
18. [Phase 0 todo](phase-0-todo.md) — execution-ready stabilization checklist, dependencies, and exit evidence.
19. [API surface](api-surface.md) — canonical `/api/v1` routes and the problem error contract.
20. [Phase 0 baseline](phase-0-baseline.md) — pre-refactor API, storage, workflow, and worktree inventory.
21. [Phase 1 todo](phase-1-todo.md) — execution-ready identity, tenancy, distribution, provider-credential, and isolation checklist.
23. [Assistant-first experience and the learning curve](19-assistant-first-experience.md) — the interaction loop, levels, capability map, story planning by conversation, and the definition of done for every feature (ADR-017). **Read this after 01.**
24. [Design direction](20-design-direction.md) — the visual and interaction character of the product, with the research behind it.
25. [Intuitive design rules](21-intuitive-design-rules.md) — the rules every screen is held to so it can be used without being taught, the sources behind them, and the review of the product against them.
25. [Plan audit, 2026-10-10](audit-2026-10-10.md) — findings by document, what was changed, and decisions needed from the owner.
27. [Phase 3 todo](phase-3-todo.md) — time, what-ifs and knowledge: state, design review, exit criteria.
26. [Phase 2.5 todo](phase-2.5-todo.md) — assistant-led creation: what is built, what is partial, and what is next.
22. [Phase 2 todo](phase-2-todo.md) — execution plan and completion dashboard for governed schema, revisioned canon, mutation review and commits, evidence assets, authoring UI, and archive recovery. Evidence: [phase-2-evidence.md](phase-2-evidence.md).
23. [Author rules, canon queries, and derived views](18-author-rules-canon-queries-and-derived-views.md) — story invariants, explanation/history queries, reader disclosure, scene contracts, derived projections, MCP, and suppressions.
- Later phase checklists: [2.6](phase-2.6-todo.md), [2.7](phase-2.7-todo.md), [4](phase-4-todo.md), [5](phase-5-todo.md), [6](phase-6-todo.md), [7](phase-7-todo.md). The [backlog](10-backlog.md) is the current status of every item.
- Post-release-one waves: [Wave 1 — encrypted R2, agent harness, inline comments, and web research](wave-1-agent-harness-todo.md) ([ADR-026](decisions/026-encrypted-r2-object-storage.md), [ADR-027](decisions/027-agent-harness-comments-and-research.md)), [Wave 2 — separate GPU media microservice (ComfyUI + LoRA training) and archive v5](wave-2-gpu-media-todo.md) ([ADR-028](decisions/028-gpu-media-microservice-comfyui-lora.md)), and [Wave 3 — human-writer workflows, real-world parallel worldbuilding & full stateful MCP](wave-3-human-writer-workflows-todo.md) ([ADR-031](decisions/031-human-writer-workflows-voice-beats-revision-beta-manuscript.md), [ADR-032](decisions/032-real-world-research-parallel-worldbuilding.md), [ADR-033](decisions/033-full-remote-control-stateful-sse-mcp.md), accepted/in progress).
- [Recovery runbooks](runbooks/README.md) — what to do when a migration fails, work piles up, the graph is behind, a provider is down, a restore or import is needed, the disk fills, or the credential key must change (OPS-004).

Architectural decisions that become settled should be recorded in `decisions/` using [the ADR template](decisions/000-template.md).

## Planning principles

- **Canon is deterministic.** Models propose; domain code validates and commits.
- **Perspective is explicit.** Objective truth, a character's belief, and narrated assertion are different records.
- **History is retained.** Changes create traceable versions instead of silently erasing prior state.
- **Retrieval is inspectable.** Every context item has a reason, source, scope, and token cost.
- **Derived stores are disposable.** The PostgreSQL journal and normalized canon can reconstruct Neo4j, search indexes, summaries, and purpose-built read models.
- **Author intent is executable data, not code.** Safe declarative invariants and scene contracts are versioned, testable, and evaluated without allowing project-supplied executable rules.
- **One vertical slice at a time.** Each delivery phase ends in a user-observable workflow, not only infrastructure.
- **Local development is first-class.** A contributor or agent should be able to validate most changes without paid APIs.
- **Open source and hosted use share one core.** Self-hosted local identity and invite-only portfolio identity enter the same scoped application contracts.
- **Tenancy is explicit; commerce is absent.** Hosted workspace isolation is foundational, while billing and platform-funded inference are not release dependencies.
- **Consistency is tiered.** Cheap deterministic checks run continuously; paid model audits escalate only where they add value.
- **Context is multimodal and authority-aware.** Text and images retain original evidence, explicit links, provenance, branch/time/POV scope, and honest provider fallbacks. Audio and video are deferred past release one (owner decision 2026-10-21).

## Status vocabulary

| Status | Meaning |
| --- | --- |
| Proposed | Direction is documented but has not been approved. |
| Accepted | Owner has confirmed the direction; record it as an ADR. |
| In progress | Implementation is underway. |
| Implemented | Acceptance criteria and quality gates pass. |
| Deferred | Intentionally excluded from the current release. |

Core domain decisions are recorded under `decisions/`. ADR-008 proposes the open-source/free distribution pivot, ADR-009 accepts invite-only tenancy through shared portfolio identity (Authentik), ADR-010 accepts multimodal context with a shared embedding-space boundary, ADR-012 makes PostgreSQL authoritative canon with Neo4j as a replayable projection (superseding ADR-011), and ADR-013 accepts warning-default declarative story invariants while making built-in integrity checks permanently blocking. ADR-014 (review workflow and high-impact gate), ADR-015 (entity handles, evidence, and checksum-stable operation evolution), and ADR-016 (projection isolation, verified restore, and legacy archives) were accepted on 2026-10-10. ADR-017 (assistant-first interaction and progressive disclosure) is accepted in effect: the owner directed work to continue on the revised plan on 2026-10-10. ADR-018–024 (plan records, source texts and rules as data, story time and what-ifs, scene context, the scene studio, scenes back into the story, connected assistants) were accepted or accepted in effect between 2026-10-11 and 2026-10-18; ADR-025 (the local model connector) is proposed. ADR-026 (encrypted Cloudflare R2 object storage and archive v5), ADR-027 (bounded agent harness, unified inline comments/patches, and opt-in web research), and ADR-028 (separate GPU media microservice for ComfyUI generation and LoRA training) are implemented on `plan-agent-harness-gpu-media` (2026-12-18) and verified with deterministic fakes/stand-ins; live-model evaluation and real CUDA/ComfyUI hardware rehearsal remain open owner gates. ADR-029 (hybrid five-role model routing, workspace/project overrides, custom OpenAI-compatible endpoints, `<think>` stripping and per-role reasoning effort, and optional hosted 18+/AUP + hard-red-line content safety) is implemented on `feat/hybrid-model-routing` (2026-12-19) stacked on PR #4 and verified with hermetic tests. ADR-030 (three-zone prose context, adaptive paragraph-snapped prior-prose window, narrative recency cues, spotlight pins, optional pre-draft beat/focus pass, and bible-echo/repetition check pass) is implemented on `feat/prose-context-zones` (2026-12-20) stacked on PR #5 and verified with hermetic tests. ADR-031 (human-writer workflows across Waves 3A–3C), ADR-032 (real-world research and parallel worldbuilding in Wave 3D), and ADR-033 (full remote-control stateful SSE MCP in Wave 3E, superseding ADR-024's transport and control ceiling) are accepted (2026-12-20/23; implementation in progress). Licensing and governance remain owner decisions in `11-decisions-and-questions.md`.

## Current repository baseline

Implemented and verified (see the per-phase evidence documents):

- Phase 0 lifecycle, ports, migrations, deterministic tests, seed/reset, stable `/api/v1`, and
  PostgreSQL/pgvector + Neo4j infrastructure
- Phase 1 OIDC/local identity, invitation-only tenancy, scoped stores, encrypted OpenRouter BYOK,
  object storage, and project transfer
- Phase 2 trustworthy canon: typed entities/facts/beliefs/events; immutable project schema
  versions; an atomic PostgreSQL journal and normalized canon; a review state machine with
  per-operation decisions and a high-impact gate evaluated in the commit transaction; naming
  policy; evidence provenance, history, tags, and compensating reverts; media identity with a
  lifecycle audit; a verified, ledgered archive restore; a replayable Neo4j projection with
  journal/canon/projection equivalence checks; and an authoring and review UI with browser
  end-to-end coverage

Phase 2 is complete and **accepted by the owner (2026-10-09)**, as is the Phase 1 evidence. Still
open and operational: the first hosted CI run and the clean-host
backup/restore rehearsal (deferred by the owner until the project is on a permanent host).
ADR-014–016 were accepted on 2026-10-10.

Built on 2026-10-09/10 outside the original sequence: the hosted deployment, the redesigned
interface, and assisted creation with the to-fill-in list (not yet verified with a real model).

The plan was audited and revised on 2026-10-10 to be assistant-first with a gentle learning curve
(ADR-017, documents 19 and 20, and the audit record).

Built on 2026-10-10/11: Phases 2.5 (assistant-led creation), 2.6 (story planning) and 2.7 (text
intake). Built on 2026-10-17: Phase 3 (story time, what-ifs, who knows what, the reader's ledger,
record-level rebasing; ADR-020), Phase 4 (explainable scene context and the passage index;
ADR-021), Phase 5 (the scene studio: drafts, checks and jobs; ADR-022) and Phase 6 (scenes read
back into the story; ADR-023). Phase 7 (release hardening) is in progress with its code-side items
done. Nine batches of open release-one items followed (2026-10-18 to 2026-10-21):
pictures prepared in a sandboxed worker, searched by meaning, given to the assistant and checked
against prose; generation-versioned search indexes and evaluation sets; consistency profiles,
dismissals in one scene and beyond it, incremental checks and check history; ready views; planning
help; voice measures and scheduled audits; a connector for a model on the author's own computer;
and key rotation. `HANDOFF.md` has each batch.

Still open:

- **Real models.** Every assistant path has run against the scripted model and the local stand-in
  only; quality with a real model is unmeasured (owner runs).
- **Owner and operational items:** a licence and governance, the first hosted CI run, the restore
  drill on a clean host, installing scheduled backups, identity recovery and MFA policy, and the
  PostgreSQL row-level security decision.
- **Remaining limits** listed per item in the backlog: search by meaning is off on the hosted site,
  no streaming, no hosted malware scanning, MCP without OAuth sign-in.
- **Deferred past release one by owner decision (2026-10-21):** audio and video (pictures are the
  only media), and Google Docs, DOCX and LaTeX import (pasted text and Markdown are the ways in).
