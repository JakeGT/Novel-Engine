"""Add world_research_dossiers and world_parallel_mappings tables (ADR-032, WLD-001).

Revision ID: 0073_world_research_dossiers
Revises: 0072_revision_ripples_and_beta
Create Date: 2026-12-23
"""

from __future__ import annotations

from alembic import op

revision = "0073_world_research_dossiers"
down_revision = "0072_revision_ripples_and_beta"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS world_research_dossiers (
            workspace_id          TEXT NOT NULL,
            project_id            TEXT NOT NULL,
            id                    TEXT NOT NULL,
            branch_id             TEXT,
            anchor_query          TEXT NOT NULL,
            era_genre_brief       TEXT NOT NULL DEFAULT '',
            parallelism_mode      TEXT NOT NULL DEFAULT 'fictional_parallel',
            effort                TEXT NOT NULL DEFAULT 'quick',
            status                TEXT NOT NULL DEFAULT 'queued',
            drill_down_entity_id  TEXT,
            job_id                TEXT,
            proposal_id           TEXT,
            content               JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_by            TEXT,
            created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (workspace_id, project_id, id)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_world_dossiers_project_branch
            ON world_research_dossiers (workspace_id, project_id, branch_id, updated_at DESC)
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS world_parallel_mappings (
            workspace_id      TEXT NOT NULL,
            project_id        TEXT NOT NULL,
            id                TEXT NOT NULL,
            branch_id         TEXT,
            dossier_id        TEXT NOT NULL,
            canon_entity_id   TEXT NOT NULL,
            fictional_name    TEXT NOT NULL,
            real_world_name   TEXT NOT NULL,
            real_world_kind   TEXT NOT NULL DEFAULT 'district',
            osm_id            TEXT,
            wikidata_id       TEXT,
            lat               DOUBLE PRECISION,
            lon               DOUBLE PRECISION,
            norm_x            DOUBLE PRECISION,
            norm_y            DOUBLE PRECISION,
            adaptation_notes  TEXT NOT NULL DEFAULT '',
            created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (workspace_id, project_id, id)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_world_parallel_mappings_entity
            ON world_parallel_mappings (workspace_id, project_id, canon_entity_id)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_world_parallel_mappings_dossier
            ON world_parallel_mappings (workspace_id, project_id, dossier_id)
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS world_parallel_mappings")
    op.execute("DROP TABLE IF EXISTS world_research_dossiers")
