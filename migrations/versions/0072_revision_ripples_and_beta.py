"""add revision ripple columns to inline_comments and beta reader tables (ADR-031)

Revision ID: 0072_revision_ripples_and_beta
Revises: 0071_character_voices_and_beats
Create Date: 2026-12-23
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0072_revision_ripples_and_beta"
down_revision: str | None = "0071_character_voices_and_beats"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE inline_comments
            ADD COLUMN IF NOT EXISTS comment_kind TEXT NOT NULL DEFAULT 'note'
                CHECK (comment_kind IN ('note', 'ripple')),
            ADD COLUMN IF NOT EXISTS origin_target_kind TEXT,
            ADD COLUMN IF NOT EXISTS origin_target_id TEXT
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_inline_comments_project_kind_status
            ON inline_comments (workspace_id, project_id, branch_id, comment_kind, status)
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS beta_reader_runs (
            workspace_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            id TEXT NOT NULL,
            branch_id TEXT,
            job_id TEXT,
            lens TEXT NOT NULL DEFAULT 'general'
                CHECK (lens IN ('general', 'genre_fan', 'skeptic', 'pacing')),
            custom_lens TEXT NOT NULL DEFAULT '',
            scope_kind TEXT NOT NULL DEFAULT 'whole',
            scope_id TEXT,
            status TEXT NOT NULL DEFAULT 'queued'
                CHECK (status IN ('queued', 'running', 'completed', 'cancelled', 'failed')),
            model TEXT NOT NULL DEFAULT '',
            scene_count INTEGER NOT NULL DEFAULT 0,
            scenes_completed INTEGER NOT NULL DEFAULT 0,
            mental_model JSONB NOT NULL DEFAULT '{}'::jsonb,
            takeaway_report JSONB,
            created_by TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            completed_at TIMESTAMPTZ,
            PRIMARY KEY (workspace_id, project_id, id)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_beta_reader_runs_project_branch
            ON beta_reader_runs (workspace_id, project_id, branch_id, created_at DESC)
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS beta_reader_notes (
            workspace_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            plan_id TEXT NOT NULL,
            scene_number INTEGER NOT NULL,
            scene_title TEXT NOT NULL DEFAULT '',
            source_id TEXT,
            version_id TEXT,
            summary_reaction TEXT NOT NULL,
            emotional_arc TEXT NOT NULL DEFAULT '',
            questions_raised JSONB NOT NULL DEFAULT '[]'::jsonb,
            predictions JSONB NOT NULL DEFAULT '[]'::jsonb,
            confusion_points JSONB NOT NULL DEFAULT '[]'::jsonb,
            highlights JSONB NOT NULL DEFAULT '[]'::jsonb,
            engagement_score INTEGER NOT NULL DEFAULT 3,
            mental_model_snapshot JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (workspace_id, project_id, id)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_beta_reader_notes_run_scene
            ON beta_reader_notes (workspace_id, project_id, run_id, scene_number ASC)
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS beta_reader_notes")
    op.execute("DROP TABLE IF EXISTS beta_reader_runs")
    op.execute("DROP INDEX IF EXISTS ix_inline_comments_project_kind_status")
    op.execute(
        """
        ALTER TABLE inline_comments
            DROP COLUMN IF EXISTS origin_target_id,
            DROP COLUMN IF EXISTS origin_target_kind,
            DROP COLUMN IF EXISTS comment_kind
        """
    )
