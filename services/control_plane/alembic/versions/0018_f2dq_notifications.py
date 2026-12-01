"""f2dq notification settings + sent-alert ledger

Revision ID: 0018_f2dq_notifications
Revises: 0017_pr_templates
Create Date: 2026-11-21
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0018_f2dq_notifications"
down_revision = "0017_pr_templates"
branch_labels = None
depends_on = None

SCHEMA = "control_plane"


def upgrade() -> None:
    op.create_table(
        "f2dq_notification_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("webhook_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("webhook_url_encrypted", sa.Text(), nullable=True),
        sa.Column("webhook_events", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("email_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("email_recipients", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("email_events", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_by", sa.String(255), nullable=True),
        schema=SCHEMA,
    )
    op.create_table(
        "f2dq_sent_alerts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("project", sa.String(120), nullable=False),
        sa.Column("channel", sa.String(16), nullable=False),
        sa.Column("alert_key", sa.String(64), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("project", "channel", "alert_key", name="uq_f2dq_sent_alerts_key"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_control_plane_f2dq_sent_alerts_project",
        "f2dq_sent_alerts",
        ["project"],
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_index("ix_control_plane_f2dq_sent_alerts_project", table_name="f2dq_sent_alerts", schema=SCHEMA)
    op.drop_table("f2dq_sent_alerts", schema=SCHEMA)
    op.drop_table("f2dq_notification_settings", schema=SCHEMA)
