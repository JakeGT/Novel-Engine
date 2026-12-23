"""Every PostgreSQL table that holds project-owned canon, workflow, or media state.

One list drives project/workspace deletion and the development reset, so a new
table cannot be forgotten by one of them. Each table carries ``workspace_id`` and
``project_id``; child tables are listed before their parents.
"""

from __future__ import annotations

CANON_PROJECT_TABLES: tuple[str, ...] = (
    # The assistant's kept threads and their turns (AST-EXP-005, AST-EXP-017), and the
    # record of each run of suggestions (AST-EXP-007, AST-EXP-013).
    "assistant_turns",
    "assistant_threads",
    "suggestion_runs",
    # Derived search vectors of every generation (CTX-012); the generations themselves
    # are install-wide and hold no project data.
    "embedding_vectors",
    # Client-side encryption envelopes for R2-stored project objects (ADR-026).
    "object_envelopes",
    # Bounded internal agent harness runs and redacted step events (ADR-027).
    "agent_run_events",
    "agent_runs",
    # Unified inline comments, replies, and targeted patches across all 4 surfaces (ADR-027).
    "inline_patches",
    "comment_replies",
    "inline_comments",
    # Real-world research dossiers and parallel worldbuilding mappings (ADR-032, WLD-001).
    "world_parallel_mappings",
    "world_research_dossiers",
    # Opt-in web research settings and cited notes (ADR-027).
    "research_notes",
    "project_research_settings",
    # Per-project AI role overrides (ADR-029).
    "project_ai_role_routes",
    # Simulated Beta Reader runs and scene-by-scene notes (ADR-031, WRT-005).
    "beta_reader_notes",
    "beta_reader_runs",
    # Per-character voice profiles, speech samples, and scene beat sheets (ADR-031).
    "scene_beat_sheets",
    "character_voice_samples",
    "character_voices",
    # Canon-grounded visual drafts, LoRA datasets/adapters, and visual styles (ADR-028).
    "visual_drafts",
    "lora_adapters",
    "lora_datasets",
    "visual_styles",
    # The story's ready views (QRY-001): derived, purged with the story, never archived.
    "read_models",
    "archive_imports",
    "delegation_seen",
    "delegation_records",
    "delegation_settings",
    "story_clocks",
    "assistant_settings",
    "consistency_runs",
    # The author's usual voice, audits on a schedule and correction plans (CON-018, CON-011).
    "voice_baselines",
    "audit_schedules",
    "correction_plans",
    # Notices for the author when a scheduled audit finishes (CON-011): counts only.
    "author_notices",
    # What each check that needs no model found for one fingerprint (CON-007): derived.
    "check_cache",
    "finding_dismissals",
    # Advisory findings on a proposal in review the author dismissed (CON-016).
    "review_dismissals",
    # Dismissals for a character or a stretch of the story, and review findings seen (CON-016).
    "scoped_dismissals",
    "review_finding_seen",
    "scene_readings",
    "draft_findings",
    "scene_drafts",
    # A draft's words while the model writes it (SCN-002): a passing copy, cleared once stored.
    "job_streams",
    "jobs",
    "story_voices",
    "text_passages",
    # The passage index's waiting list (CTX-005) and summaries of scenes (CTX-006).
    "passage_index_waiting",
    "scene_summaries",
    # Summaries of whole arcs and beats (CTX-006).
    "part_summaries",
    "context_manifests",
    "media_lifecycle_events",
    # Two-step picture uploads waiting to be finished (AST-002): no story words.
    "media_uploads",
    "media_observations",
    "media_segments",
    "media_variants",
    "media_processing",
    "canon_evidence",
    "canon_entity_external_ids",
    "asset_links",
    "media_asset_versions",
    "media_assets",
    "canon_tag_history",
    "canon_tags",
    "projection_watermarks",
    "canon_record_versions",
    "canon_provenance",
    "plan_items",
    "canon_events",
    "canon_beliefs",
    "canon_facts",
    "canon_entities",
    "outbox_messages",
    "canon_revisions",
    "commit_attempts",
    "commit_envelopes",
    "mutation_transitions",
    "operation_decisions",
    "review_decisions",
    "mutation_operation_revisions",
    "mutation_operations",
    "branch_reservations",
    "mutation_sets",
    "branches",
    "schema_versions",
)

__all__ = ["CANON_PROJECT_TABLES"]
