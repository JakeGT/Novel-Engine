"""visual generation, two-tier GPU routing, LoRA datasets/adapters, and visual drafts (ADR-028)

Revision ID: 0068_visual_generation
Revises: 0067_web_research
Create Date: 2026-12-18

Secrets (bearer tokens, webhook signing secrets) are envelope-encrypted under
``CREDENTIAL_KEK`` and rotatable via ``make rekey``.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0068_visual_generation"
down_revision: str | None = "0067_web_research"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS site_gpu_setup (
            id INTEGER PRIMARY KEY,
            base_url TEXT NOT NULL DEFAULT '',
            daily_image_quota INTEGER NOT NULL DEFAULT 50,
            daily_lora_quota INTEGER NOT NULL DEFAULT 2,
            enabled BOOLEAN NOT NULL DEFAULT FALSE,
            webhook_secret_last4 TEXT NOT NULL DEFAULT '',
            updated_by TEXT,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS site_gpu_secrets (
            id TEXT PRIMARY KEY,
            key_version INTEGER NOT NULL DEFAULT 1,
            sealed_bearer TEXT NOT NULL DEFAULT '',
            sealed_webhook_secret TEXT NOT NULL DEFAULT '',
            key_last4 TEXT NOT NULL DEFAULT '',
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS workspace_gpu_endpoints (
            workspace_id TEXT PRIMARY KEY,
            base_url TEXT NOT NULL DEFAULT '',
            enabled BOOLEAN NOT NULL DEFAULT FALSE,
            allow_custom_workflows BOOLEAN NOT NULL DEFAULT FALSE,
            key_version INTEGER NOT NULL DEFAULT 1,
            sealed_bearer TEXT NOT NULL DEFAULT '',
            sealed_webhook_secret TEXT NOT NULL DEFAULT '',
            key_last4 TEXT NOT NULL DEFAULT '',
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS gpu_usage_ledger (
            workspace_id TEXT NOT NULL,
            day DATE NOT NULL,
            images_used INTEGER NOT NULL DEFAULT 0,
            loras_used INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (workspace_id, day)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS visual_styles (
            workspace_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            theme_id TEXT NOT NULL DEFAULT 'realism',
            base_checkpoint TEXT NOT NULL DEFAULT 'flux-dev-v1',
            seed_policy TEXT NOT NULL DEFAULT 'random',
            negative_guidance TEXT NOT NULL DEFAULT '',
            style_lora_id TEXT,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (workspace_id, project_id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS lora_datasets (
            workspace_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            id TEXT NOT NULL,
            entity_id TEXT,
            scope_kind TEXT NOT NULL,
            trigger_word TEXT NOT NULL,
            items_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            bundle_object_key TEXT,
            bundle_sha256 TEXT,
            locked_at TIMESTAMPTZ,
            created_by TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (workspace_id, project_id, id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS lora_adapters (
            workspace_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            id TEXT NOT NULL,
            dataset_id TEXT,
            entity_id TEXT,
            scope_kind TEXT NOT NULL,
            name TEXT NOT NULL,
            trigger_word TEXT NOT NULL,
            theme_id TEXT NOT NULL,
            base_checkpoint TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft',
            branch_id TEXT,
            applies_from BIGINT,
            applies_until BIGINT,
            weights_object_key TEXT,
            weights_sha256 TEXT,
            weights_bytes BIGINT NOT NULL DEFAULT 0,
            validation_grid_key TEXT,
            recipe_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            default_strength DOUBLE PRECISION NOT NULL DEFAULT 0.85,
            created_by TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            activated_at TIMESTAMPTZ,
            PRIMARY KEY (workspace_id, project_id, id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS visual_drafts (
            workspace_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            id TEXT NOT NULL,
            branch_id TEXT,
            target_kind TEXT NOT NULL,
            target_id TEXT NOT NULL,
            task TEXT NOT NULL,
            theme_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued',
            story_time BIGINT,
            prompt_text TEXT NOT NULL DEFAULT '',
            negative_prompt TEXT NOT NULL DEFAULT '',
            manifest_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            object_key TEXT,
            preview_key TEXT,
            thumb_key TEXT,
            sha256 TEXT,
            width INTEGER NOT NULL DEFAULT 0,
            height INTEGER NOT NULL DEFAULT 0,
            seed BIGINT,
            kept_asset_id TEXT,
            kept_version_id TEXT,
            job_id TEXT,
            created_by TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (workspace_id, project_id, id)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_visual_drafts_target
        ON visual_drafts (workspace_id, project_id, target_kind, target_id)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_lora_adapters_entity
        ON lora_adapters (workspace_id, project_id, entity_id, status)
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_lora_adapters_entity")
    op.execute("DROP INDEX IF EXISTS ix_visual_drafts_target")
    op.execute("DROP TABLE IF EXISTS visual_drafts")
    op.execute("DROP TABLE IF EXISTS lora_adapters")
    op.execute("DROP TABLE IF EXISTS lora_datasets")
    op.execute("DROP TABLE IF EXISTS visual_styles")
    op.execute("DROP TABLE IF EXISTS gpu_usage_ledger")
    op.execute("DROP TABLE IF EXISTS workspace_gpu_endpoints")
    op.execute("DROP TABLE IF EXISTS site_gpu_secrets")
    op.execute("DROP TABLE IF EXISTS site_gpu_setup")
