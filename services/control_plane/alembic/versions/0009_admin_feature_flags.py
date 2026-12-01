"""admin_feature_flags

Revision ID: 0009_admin_feature_flags
Revises: 0008_avatar_data
Create Date: 2026-09-18

Promote the admin feature-flag store from a per-pod JSON
file (``/tmp/control-plane/feature_flags.json``) to a real Postgres
table so toggles survive pod restarts and are consistent across replicas.

The previous design was documented as "ephemeral, per-pod" in the
module's own docstring; every rolling deploy reset every operator toggle
to its default. The new ``control_plane.admin_feature_flags`` table is
the single source of truth; ``app/routers/admin.py`` keeps a 5-second
in-process cache so the read path doesn't hammer the DB.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0009_admin_feature_flags"
down_revision = "0008_avatar_data"
branch_labels = None
depends_on = None

SCHEMA = "control_plane"


def upgrade() -> None:
    op.create_table(
        "admin_feature_flags",
        sa.Column("key", sa.Text(), primary_key=True, nullable=False),
        sa.Column(
            "value",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_by", sa.Text(), nullable=True),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_table("admin_feature_flags", schema=SCHEMA)
