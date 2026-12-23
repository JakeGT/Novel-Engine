"""Add granular MCP access key scopes and review_decisions machine_approved provenance (ADR-033, MCP-001).

Revision ID: 0074_mcp_access_key_scopes
Revises: 0073_world_research_dossiers
Create Date: 2026-12-23
"""

from __future__ import annotations

from alembic import op

revision = "0074_mcp_access_key_scopes"
down_revision = "0073_world_research_dossiers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE access_keys
            ADD COLUMN IF NOT EXISTS scopes JSONB NOT NULL DEFAULT '["read_only"]'::jsonb
        """
    )
    op.execute(
        """
        UPDATE access_keys
        SET scopes = '["read_only", "suggest_canon"]'::jsonb
        WHERE may_suggest = TRUE AND scopes = '["read_only"]'::jsonb
        """
    )
    op.execute(
        """
        ALTER TABLE review_decisions
            ADD COLUMN IF NOT EXISTS machine_approved BOOLEAN NOT NULL DEFAULT FALSE
        """
    )
    op.execute(
        """
        ALTER TABLE review_decisions
            ADD COLUMN IF NOT EXISTS approved_by_key_id TEXT
        """
    )


def downgrade() -> None:
    op.execute("ALTER TABLE review_decisions DROP COLUMN IF EXISTS approved_by_key_id")
    op.execute("ALTER TABLE review_decisions DROP COLUMN IF EXISTS machine_approved")
    op.execute("ALTER TABLE access_keys DROP COLUMN IF EXISTS scopes")
