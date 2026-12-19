"""hybrid per-role AI routing, custom endpoints, and hosted AUP acceptances (ADR-029)

Revision ID: 0069_hybrid_ai_routing
Revises: 0068_visual_generation
Create Date: 2026-12-19

Adds:
- ``workspace_ai_endpoints``: named workspace OpenAI-compatible endpoints with optional
  envelope-encrypted API keys under ``CREDENTIAL_KEK``.
- ``workspace_ai_role_routes``: optional workspace-level per-role (draft/agent/check/
  extract/vision) provider, model, and reasoning-effort overrides.
- ``project_ai_role_routes``: optional per-project role overrides (registered in
  ``canon_tables.py`` so project deletion and reset clean them up).
- ``user_aup_acceptances``: versioned hosted 18+/AUP confirmation timestamps per user.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0069_hybrid_ai_routing"
down_revision: str | None = "0068_visual_generation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS workspace_ai_endpoints (
            workspace_id TEXT NOT NULL,
            id TEXT NOT NULL,
            label TEXT NOT NULL,
            base_url TEXT NOT NULL,
            structured_mode TEXT NOT NULL DEFAULT 'schema',
            supports_images BOOLEAN NOT NULL DEFAULT FALSE,
            supports_streaming BOOLEAN NOT NULL DEFAULT TRUE,
            key_version INTEGER NOT NULL DEFAULT 1,
            sealed_dek TEXT NOT NULL DEFAULT '',
            sealed_secret TEXT NOT NULL DEFAULT '',
            key_hint TEXT NOT NULL DEFAULT '',
            created_by TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (workspace_id, id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS workspace_ai_role_routes (
            workspace_id TEXT NOT NULL,
            role TEXT NOT NULL,
            provider TEXT NOT NULL,
            model TEXT NOT NULL,
            reasoning_effort TEXT NOT NULL DEFAULT 'default',
            updated_by TEXT,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (workspace_id, role)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS project_ai_role_routes (
            workspace_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            role TEXT NOT NULL,
            provider TEXT NOT NULL,
            model TEXT NOT NULL,
            reasoning_effort TEXT NOT NULL DEFAULT 'default',
            updated_by TEXT,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (workspace_id, project_id, role)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS user_aup_acceptances (
            user_id TEXT NOT NULL,
            aup_version TEXT NOT NULL,
            accepted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, aup_version)
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS user_aup_acceptances")
    op.execute("DROP TABLE IF EXISTS project_ai_role_routes")
    op.execute("DROP TABLE IF EXISTS workspace_ai_role_routes")
    op.execute("DROP TABLE IF EXISTS workspace_ai_endpoints")
