"""agent runs: bounded internal agent harness ledger and redacted step trace (ADR-027)

Revision ID: 0065_agent_runs
Revises: 0064_object_envelopes
Create Date: 2026-12-18

Records run status, token counts, ``web_touched`` taint flag (blocking AST-EXP-015
auto-approval), and append-only redacted step events (no story prose).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0065_agent_runs"
down_revision: str | None = "0064_object_envelopes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_runs (
            workspace_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            id TEXT NOT NULL,
            mode TEXT NOT NULL,
            status TEXT NOT NULL,
            branch_id TEXT,
            target_kind TEXT,
            target_id TEXT,
            job_id TEXT,
            actor_user_id TEXT,
            rounds_used INTEGER NOT NULL DEFAULT 0,
            tool_calls_used INTEGER NOT NULL DEFAULT 0,
            prompt_tokens INTEGER NOT NULL DEFAULT 0,
            completion_tokens INTEGER NOT NULL DEFAULT 0,
            web_touched BOOLEAN NOT NULL DEFAULT FALSE,
            summary TEXT NOT NULL DEFAULT '',
            error_code TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            finished_at TIMESTAMPTZ,
            PRIMARY KEY (workspace_id, project_id, id)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_agent_runs_project_created
        ON agent_runs (workspace_id, project_id, created_at DESC)
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_run_events (
            workspace_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            seq INTEGER NOT NULL,
            kind TEXT NOT NULL,
            name TEXT NOT NULL,
            outcome TEXT NOT NULL,
            label TEXT NOT NULL,
            duration_ms DOUBLE PRECISION NOT NULL DEFAULT 0,
            tokens_delta INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (workspace_id, project_id, run_id, seq),
            FOREIGN KEY (workspace_id, project_id, run_id)
                REFERENCES agent_runs (workspace_id, project_id, id)
                ON DELETE CASCADE
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS agent_run_events")
    op.execute("DROP INDEX IF EXISTS ix_agent_runs_project_created")
    op.execute("DROP TABLE IF EXISTS agent_runs")
