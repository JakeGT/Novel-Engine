"""add character voices, speech samples, scene beat sheets, and draft mode (ADR-031)

Revision ID: 0071_character_voices_and_beats
Revises: 0070_check_pass_repetition
Create Date: 2026-12-23
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0071_character_voices_and_beats"
down_revision: str | None = "0070_check_pass_repetition"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS character_voices (
            workspace_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            id TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            branch_id TEXT,
            applies_from DOUBLE PRECISION,
            applies_until DOUBLE PRECISION,
            speech_rules JSONB NOT NULL DEFAULT '{}'::jsonb,
            updated_by TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (workspace_id, project_id, id)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_character_voices_entity_branch
            ON character_voices (workspace_id, project_id, entity_id, branch_id)
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS character_voice_samples (
            workspace_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            id TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            branch_id TEXT,
            line TEXT NOT NULL,
            register_tag TEXT NOT NULL DEFAULT '',
            partner_entity_id TEXT,
            note TEXT NOT NULL DEFAULT '',
            origin TEXT NOT NULL DEFAULT 'author'
                CHECK (origin IN ('author', 'harvested', 'audition')),
            status TEXT NOT NULL DEFAULT 'kept'
                CHECK (status IN ('proposed', 'kept', 'discarded')),
            pinned BOOLEAN NOT NULL DEFAULT FALSE,
            source_text_id TEXT,
            version_id TEXT,
            created_by TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (workspace_id, project_id, id)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_character_voice_samples_lookup
            ON character_voice_samples (workspace_id, project_id, entity_id, branch_id, status)
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS scene_beat_sheets (
            workspace_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            id TEXT NOT NULL,
            plan_id TEXT NOT NULL,
            branch_id TEXT,
            opening_bridge TEXT NOT NULL DEFAULT '',
            beats JSONB NOT NULL DEFAULT '[]'::jsonb,
            show_details JSONB NOT NULL DEFAULT '[]'::jsonb,
            keep_silent JSONB NOT NULL DEFAULT '[]'::jsonb,
            updated_by TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (workspace_id, project_id, id)
        )
        """
    )
    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_scene_beat_sheets_plan_branch
            ON scene_beat_sheets (workspace_id, project_id, plan_id, COALESCE(branch_id, ''))
        """
    )

    op.execute(
        """
        ALTER TABLE scene_drafts
            ADD COLUMN IF NOT EXISTS draft_mode TEXT NOT NULL DEFAULT 'whole'
                CHECK (draft_mode IN ('whole', 'continue')),
            ADD COLUMN IF NOT EXISTS target_beat_ids JSONB NOT NULL DEFAULT '[]'::jsonb
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE scene_drafts
            DROP COLUMN IF EXISTS target_beat_ids,
            DROP COLUMN IF EXISTS draft_mode
        """
    )
    op.execute("DROP INDEX IF EXISTS uq_scene_beat_sheets_plan_branch")
    op.execute("DROP TABLE IF EXISTS scene_beat_sheets")
    op.execute("DROP INDEX IF EXISTS ix_character_voice_samples_lookup")
    op.execute("DROP TABLE IF EXISTS character_voice_samples")
    op.execute("DROP INDEX IF EXISTS ix_character_voices_entity_branch")
    op.execute("DROP TABLE IF EXISTS character_voices")
