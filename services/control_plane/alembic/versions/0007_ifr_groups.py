"""iframe_sites_required_groups

Revision ID: 0007_iframe_sites_required_groups
Revises: 0006_modules_and_iframe_sites
Create Date: 2026-09-17

RBAC. Adds ``required_groups JSONB`` to ``iframe_sites`` so the
admin panel can scope each custom iframe mount to a list of group
paths. The /api/insights/specs endpoint unions this column with the
legacy section-based gate so existing rows (empty ``required_groups``)
keep working unchanged.

Downgrade drops the column (data is non-recoverable; the legacy section
gate picks back up automatically).
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0007_ifr_groups"
down_revision = "0006_modules_and_iframe_sites"
branch_labels = None
depends_on = None


SCHEMA = "control_plane"


def upgrade() -> None:
    op.add_column(
        "iframe_sites",
        sa.Column(
            "required_groups",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_iframe_sites_required_groups",
        "iframe_sites",
        ["required_groups"],
        postgresql_using="gin",
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_iframe_sites_required_groups",
        table_name="iframe_sites",
        schema=SCHEMA,
    )
    op.drop_column("iframe_sites", "required_groups", schema=SCHEMA)