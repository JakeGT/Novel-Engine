"""object envelopes: client-side encryption metadata for R2 objects (ADR-026)

Revision ID: 0064_object_envelopes
Revises: 0063_site_search_setup
Create Date: 2026-12-18

Tracks per-object wrapped data encryption keys (DEKs), framing parameters, and
plaintext/ciphertext SHA-256 checksums for objects encrypted client-side before
upload to Cloudflare R2.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0064_object_envelopes"
down_revision: str | None = "0063_site_search_setup"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS object_envelopes (
            workspace_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            object_key TEXT NOT NULL,
            content_type TEXT NOT NULL DEFAULT 'application/octet-stream',
            key_version INTEGER NOT NULL,
            wrapped_dek TEXT NOT NULL,
            framing_version INTEGER NOT NULL DEFAULT 1,
            chunk_size INTEGER NOT NULL CHECK (chunk_size > 0),
            plaintext_bytes BIGINT NOT NULL CHECK (plaintext_bytes >= 0),
            plaintext_sha256 TEXT NOT NULL,
            ciphertext_bytes BIGINT NOT NULL CHECK (ciphertext_bytes >= 0),
            ciphertext_sha256 TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (workspace_id, project_id, object_key)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_object_envelopes_key_version
        ON object_envelopes (key_version)
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_object_envelopes_key_version")
    op.execute("DROP TABLE IF EXISTS object_envelopes")
