"""schedule_enabled

Revision ID: 0012_schedule_enabled
Revises: 0011_branding_logos
Create Date: 2026-10-16

Splits the schedule switch out of the enrollment flag on the two
project registries:

  * ``enabled``        — enrollment, owned by the filesystem sync
                         (``DATA_QUALITY`` flag / project dir present).
                         ``False`` hides the project — this is NOT the
                         schedule switch.
  * ``schedule_enabled`` — the operator-facing schedule toggle written
                         by ``PATCH /api/{f2dq,f2dc}/projects/<name>/settings``.
                         ``False`` means "no cron job: manual runs only";
                         the project stays listed with a
                         ``schedule disabled · manual only`` marker.

Both tables get ``boolean NOT NULL DEFAULT true`` so every existing row
keeps its current behaviour (schedule on) after the upgrade.
"""
from alembic import op
import sqlalchemy as sa

revision = "0012_schedule_enabled"
down_revision = "0011_branding_logos"
branch_labels = None
depends_on = None

SCHEMA = "control_plane"

_TABLES = ("f2dq_projects", "f2dc_projects")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(
            table,
            sa.Column(
                "schedule_enabled",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("true"),
            ),
            schema=SCHEMA,
        )


def downgrade() -> None:
    for table in _TABLES:
        op.drop_column(table, "schedule_enabled", schema=SCHEMA)
