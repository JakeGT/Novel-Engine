"""web research: opt-in workspace keys, project toggle, and cited research notes (ADR-027)

Revision ID: 0067_web_research
Revises: 0066_inline_comments
Create Date: 2026-12-18

``project_research_settings.enabled`` defaults to FALSE so web access is always opt-in.
Search API keys are envelope-encrypted under ``CREDENTIAL_KEK``.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0067_web_research"
down_revision: str | None = "0066_inline_comments"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS workspace_research_settings (
            workspace_id TEXT PRIMARY KEY,
            provider TEXT NOT NULL DEFAULT 'none',
            allow_native_search BOOLEAN NOT NULL DEFAULT FALSE,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS workspace_research_keys (
            workspace_id TEXT NOT NULL,
            provider TEXT NOT NULL,
            key_version INTEGER NOT NULL DEFAULT 1,
            sealed_dek TEXT NOT NULL,
            sealed_secret TEXT NOT NULL,
            hint TEXT NOT NULL DEFAULT '',
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (workspace_id, provider)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS project_research_settings (
            workspace_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            enabled BOOLEAN NOT NULL DEFAULT FALSE,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (workspace_id, project_id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS research_notes (
            workspace_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            id TEXT NOT NULL,
            query TEXT NOT NULL,
            url TEXT NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            excerpt TEXT NOT NULL,
            provider TEXT NOT NULL DEFAULT '',
            target_kind TEXT,
            target_id TEXT,
            created_by TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (workspace_id, project_id, id)
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS research_notes")
    op.execute("DROP TABLE IF EXISTS project_research_settings")
    op.execute("DROP TABLE IF EXISTS workspace_research_keys")
    op.execute("DROP TABLE IF EXISTS workspace_research_settings")
