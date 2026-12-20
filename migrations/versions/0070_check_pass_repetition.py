"""allow the repetition check pass in draft_findings.check_pass (ADR-030)

Revision ID: 0070_check_pass_repetition
Revises: 0069_hybrid_ai_routing
Create Date: 2026-12-20

ADR-030 added the optional ``repetition`` check pass to ``CheckPass``. Extend
the ``draft_findings_check_pass_known`` constraint introduced in 0061 so
PostgreSQL accepts notes recorded by the repetition pass.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0070_check_pass_repetition"
down_revision: str | None = "0069_hybrid_ai_routing"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NAME = "draft_findings_check_pass_known"
_BEFORE = (
    "'viewpoint', 'continuity', 'plan', 'voice', 'clarity', "
    "'pictures', 'motivation', 'physical', 'world'"
)
_NOW = _BEFORE + ", 'repetition'"


def upgrade() -> None:
    op.execute(f"ALTER TABLE draft_findings DROP CONSTRAINT IF EXISTS {_NAME}")
    op.execute(
        f"ALTER TABLE draft_findings ADD CONSTRAINT {_NAME} "
        f"CHECK (check_pass IS NULL OR check_pass IN ({_NOW}))"
    )


def downgrade() -> None:
    op.execute(
        f"UPDATE draft_findings SET check_pass = NULL "
        f"WHERE check_pass IS NOT NULL AND check_pass NOT IN ({_BEFORE})"
    )
    op.execute(f"ALTER TABLE draft_findings DROP CONSTRAINT IF EXISTS {_NAME}")
    op.execute(
        f"ALTER TABLE draft_findings ADD CONSTRAINT {_NAME} "
        f"CHECK (check_pass IS NULL OR check_pass IN ({_BEFORE}))"
    )
