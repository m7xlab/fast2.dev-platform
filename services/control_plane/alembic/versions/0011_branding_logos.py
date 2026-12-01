"""branding_logos

Revision ID: 0011_branding_logos
Revises: 0010_nav_sections
Create Date: 2026-09-28

Admin → Appearance — adds ``control_plane.branding_logos`` so an
operator can replace the default fast2.dev logos with their own company
logo. One row per slot (``vertical`` = login page, ``horizontal`` = app
header); the image is stored base64-encoded in ``data_b64``.

No seed rows: an empty table means "use the bundled fast2.dev logos".

Table fields (synthetic example):
  slot=vertical, data_b64=iVBORw0KGgo..., mime=image/png,
  version=3f2a9c1b7d4e, size_bytes=48213,
  updated_at=timestamptz now(), updated_by=administrator
"""
from alembic import op
import sqlalchemy as sa

revision = "0011_branding_logos"
down_revision = "0010_nav_sections"
branch_labels = None
depends_on = None

SCHEMA = "control_plane"


def upgrade() -> None:
    op.create_table(
        "branding_logos",
        sa.Column("slot", sa.String(16), primary_key=True, nullable=False),
        sa.Column("data_b64", sa.Text(), nullable=False),
        sa.Column("mime", sa.String(32), nullable=False),
        sa.Column("version", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("updated_by", sa.String(255), nullable=True),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_table("branding_logos", schema=SCHEMA)
