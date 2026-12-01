"""DCDQ meta-collector tables

Revision ID: 0002_dcdq_metadata
Revises: 0001_initial
Create Date: 2026-09-13

Mirrors ``services/console/meta-api/app/db.py`` schema-agnostic table definitions
(``ensure_table_data_catalog``, ``ensure_table_data_quality``,
``ensure_user_groups_table``, ``ensure_resource_access_table``).
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0002_dcdq_metadata"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "data_catalog_metadata",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("avatars_url", sa.String(512)),
        sa.Column("dbt_project_name", sa.String(255), nullable=False, unique=True, index=True),
        sa.Column("dbt_project_version", sa.String(255), nullable=False),
        sa.Column("dbt_project_owner", sa.String(255), nullable=False),
        sa.Column(
            "dbt_project_tags",
            postgresql.ARRAY(sa.String),
            nullable=False,
            server_default=sa.text("'{}'::varchar[]"),
        ),
        sa.Column("dbt_project_endpoint_link", sa.String(512), nullable=False),
        sa.Column("dbt_project_deployment_name", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()")),
        sa.Column("online_status", sa.String(32), nullable=False, server_default="unknown"),
        sa.Column(
            "extra",
            postgresql.JSONB,
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        schema="control_plane",
    )

    op.create_table(
        "data_quality_metadata",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("avatars_url", sa.String(512)),
        sa.Column("dbt_project_name", sa.String(255), nullable=False, unique=True, index=True),
        sa.Column("dbt_project_version", sa.String(255), nullable=False),
        sa.Column("dbt_project_owner", sa.String(255), nullable=False),
        sa.Column(
            "dbt_project_tags",
            postgresql.ARRAY(sa.String),
            nullable=False,
            server_default=sa.text("'{}'::varchar[]"),
        ),
        sa.Column("dbt_project_endpoint_link", sa.String(512), nullable=False),
        sa.Column("dbt_project_deployment_name", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()")),
        sa.Column("online_status", sa.String(32), nullable=False, server_default="unknown"),
        sa.Column(
            "extra",
            postgresql.JSONB,
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        schema="control_plane",
    )

    op.create_table(
        "user_groups",
        sa.Column("group_id", sa.Integer, primary_key=True),
        sa.Column("group_name", sa.String(255), nullable=False, unique=True, index=True),
        schema="control_plane",
    )

    op.create_table(
        "resource_access",
        sa.Column("access_id", sa.Integer, primary_key=True),
        sa.Column(
            "group_id",
            sa.Integer,
            sa.ForeignKey("control_plane.user_groups.group_id"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "resource_id",
            sa.Integer,
            sa.ForeignKey("control_plane.data_catalog_metadata.id"),
            nullable=False,
            index=True,
        ),
        sa.Column("access_type", sa.String(32), nullable=False),
        schema="control_plane",
    )


def downgrade() -> None:
    op.drop_table("resource_access", schema="control_plane")
    op.drop_table("user_groups", schema="control_plane")
    op.drop_table("data_quality_metadata", schema="control_plane")
    op.drop_table("data_catalog_metadata", schema="control_plane")
