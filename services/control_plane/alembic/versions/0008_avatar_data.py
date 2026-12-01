"""avatar_data

Revision ID: 0008_avatar_data
Revises: 0007_ifr_groups
Create Date: 2026-09-17

Store avatar PNGs in Postgres BYTEA instead of RustFS.

The previous implementation wrote the re-encoded 256x256 PNG
to RustFS via the ``minio`` client (same path dbt artifacts use). That
worked, but it required the control-plane pod to have read+write
credentials on the dbt-project-archive bucket and depended on the
ingress-mounted S3 endpoint being reachable from the cluster. Avatars
are tiny (<=5 MiB, re-encoded to 256x256 PNG ~20-80 KiB) and per-user,
so they're a much better fit for a database column than for an object
store.

This migration adds ``users.avatar_data LargeBinary NULL`` plus a
companion ``users.avatar_mime VARCHAR(32) NULL``. The avatar_url column
keeps storing the same-origin proxy URL ``/api/profile/avatar/{id}``
which now serves the bytes straight from Postgres instead of redirecting
to RustFS.

Down-migration drops both columns. Existing rows keep their
``avatar_url`` so the SPA still has *something* to render (the URL will
404 until the user re-uploads, which matches the legacy disk-storage
fallback behaviour).
"""
from alembic import op
import sqlalchemy as sa

revision = "0008_avatar_data"
down_revision = "0007_ifr_groups"
branch_labels = None
depends_on = None


SCHEMA = "control_plane"


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("avatar_data", sa.LargeBinary(), nullable=True),
        schema=SCHEMA,
    )
    op.add_column(
        "users",
        sa.Column("avatar_mime", sa.String(length=32), nullable=True),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("users", "avatar_mime", schema=SCHEMA)
    op.drop_column("users", "avatar_data", schema=SCHEMA)