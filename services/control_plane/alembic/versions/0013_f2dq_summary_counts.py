"""f2dq summary metric columns

Revision ID: 0013_f2dq_summary_counts
Revises: 0012_schedule_enabled
Create Date: 2026-10-17

``list_projects`` / ``get_project`` serve the ProjectCard alert / drift /
test counts from the DB instead of parsing the f2dq report JSONs on
every request (the 500-project startup scale-up). The columns are filled
by the post-regen hook in ``app.services.quality.runner`` and by the
post-boot background metrics refresh
(``app.main.background_metrics_refresh``).

``NOT NULL DEFAULT 0`` keeps existing rows renderable (zero metrics)
until the first background refresh fills them.
"""
from alembic import op
import sqlalchemy as sa

revision = "0013_f2dq_summary_counts"
down_revision = "0012_schedule_enabled"
branch_labels = None
depends_on = None

SCHEMA = "control_plane"

_COLUMNS = ("alert_count", "schema_drift_count", "test_count")


def upgrade() -> None:
    for col in _COLUMNS:
        op.add_column(
            "f2dq_projects",
            sa.Column(
                col,
                sa.Integer(),
                nullable=False,
                server_default=sa.text("0"),
            ),
            schema=SCHEMA,
        )


def downgrade() -> None:
    for col in reversed(_COLUMNS):
        op.drop_column("f2dq_projects", col, schema=SCHEMA)
