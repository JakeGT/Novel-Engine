"""inline comments: unified margin comments, replies, and targeted patches (ADR-027)

Revision ID: 0066_inline_comments
Revises: 0065_agent_runs
Create Date: 2026-12-18

Covers all four authoring surfaces: scenes, source texts, plan items, and entities.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0066_inline_comments"
down_revision: str | None = "0065_agent_runs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS inline_comments (
            workspace_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            id TEXT NOT NULL,
            branch_id TEXT,
            target_kind TEXT NOT NULL,
            target_id TEXT NOT NULL,
            target_field TEXT NOT NULL DEFAULT '',
            version_id TEXT NOT NULL DEFAULT '',
            anchor_start INTEGER NOT NULL DEFAULT 0,
            anchor_end INTEGER NOT NULL DEFAULT 0,
            quote TEXT NOT NULL,
            prefix TEXT NOT NULL DEFAULT '',
            suffix TEXT NOT NULL DEFAULT '',
            author_kind TEXT NOT NULL DEFAULT 'author',
            author_user_id TEXT,
            body TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            source_finding_id TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (workspace_id, project_id, id)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_inline_comments_target
        ON inline_comments (workspace_id, project_id, target_kind, target_id, created_at)
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS comment_replies (
            workspace_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            id TEXT NOT NULL,
            comment_id TEXT NOT NULL,
            author_kind TEXT NOT NULL,
            author_user_id TEXT,
            body TEXT NOT NULL,
            agent_run_id TEXT,
            proposal_id TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (workspace_id, project_id, id),
            FOREIGN KEY (workspace_id, project_id, comment_id)
                REFERENCES inline_comments (workspace_id, project_id, id)
                ON DELETE CASCADE
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS inline_patches (
            workspace_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            id TEXT NOT NULL,
            comment_id TEXT NOT NULL,
            target_kind TEXT NOT NULL,
            target_id TEXT NOT NULL,
            target_field TEXT NOT NULL DEFAULT '',
            version_id TEXT NOT NULL DEFAULT '',
            anchor_start INTEGER NOT NULL DEFAULT 0,
            anchor_end INTEGER NOT NULL DEFAULT 0,
            quote TEXT NOT NULL,
            prefix TEXT NOT NULL DEFAULT '',
            suffix TEXT NOT NULL DEFAULT '',
            replacement TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'proposed',
            applied_version_id TEXT,
            agent_run_id TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            decided_at TIMESTAMPTZ,
            PRIMARY KEY (workspace_id, project_id, id),
            FOREIGN KEY (workspace_id, project_id, comment_id)
                REFERENCES inline_comments (workspace_id, project_id, id)
                ON DELETE CASCADE
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS inline_patches")
    op.execute("DROP TABLE IF EXISTS comment_replies")
    op.execute("DROP INDEX IF EXISTS ix_inline_comments_target")
    op.execute("DROP TABLE IF EXISTS inline_comments")
