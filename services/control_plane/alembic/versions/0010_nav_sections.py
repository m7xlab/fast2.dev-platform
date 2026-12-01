"""nav_sections

Revision ID: 0010_nav_sections
Revises: 0009_admin_feature_flags
Create Date: 2026-09-22

Adds ``control_plane.nav_sections`` so iframe sites can be placed under
any sidebar group (Workspace / Platform / Insights / Operations /
External) and so admins can create additional sections. Seeds the five
built-in sections so the existing menu does not disappear.

Called by: alembic upgrade (``RUN_MIGRATIONS_ON_STARTUP`` in app/main.py).
No prior 0010_* migration exists (latest was 0009_admin_feature_flags).

Table fields (synthetic example):
  key=platform, label=Platform, sort_order=20, link_mode=iframe,
  system=true, icon=Workflow, created_at/updated_at=timestamptz now()
"""
from alembic import op
import sqlalchemy as sa

revision = "0010_nav_sections"
down_revision = "0009_admin_feature_flags"
branch_labels = None
depends_on = None

SCHEMA = "control_plane"

_SEED = [
    # key, label, sort_order, link_mode, system, icon
    ("workspace", "Workspace", 10, "iframe", True, "User"),
    ("platform", "Platform", 20, "iframe", True, "Workflow"),
    ("insights", "Insights", 30, "iframe", True, "LineChart"),
    ("operations", "Operations", 40, "iframe", True, "Server"),
    ("external", "External", 50, "external", True, "Cloud"),
]


def upgrade() -> None:
    op.create_table(
        "nav_sections",
        sa.Column("key", sa.String(64), primary_key=True, nullable=False),
        sa.Column("label", sa.String(120), nullable=False),
        sa.Column(
            "sort_order",
            sa.Integer(),
            nullable=False,
            server_default="100",
        ),
        sa.Column(
            "link_mode",
            sa.String(16),
            nullable=False,
            server_default="iframe",
        ),
        sa.Column(
            "system",
            sa.Boolean(),
            nullable=False,
            server_default="false",
        ),
        sa.Column("icon", sa.String(64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_nav_sections_sort_order",
        "nav_sections",
        ["sort_order"],
        schema=SCHEMA,
    )

    sections = sa.table(
        "nav_sections",
        sa.column("key", sa.String),
        sa.column("label", sa.String),
        sa.column("sort_order", sa.Integer),
        sa.column("link_mode", sa.String),
        sa.column("system", sa.Boolean),
        sa.column("icon", sa.String),
        schema=SCHEMA,
    )
    op.bulk_insert(
        sections,
        [
            {
                "key": key,
                "label": label,
                "sort_order": sort_order,
                "link_mode": link_mode,
                "system": system,
                "icon": icon,
            }
            for key, label, sort_order, link_mode, system, icon in _SEED
        ],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_nav_sections_sort_order",
        table_name="nav_sections",
        schema=SCHEMA,
    )
    op.drop_table("nav_sections", schema=SCHEMA)
