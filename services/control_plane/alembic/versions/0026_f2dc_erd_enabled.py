"""per-project switch for the Data Catalog entity-relationship diagram

Revision ID: 0026_f2dc_erd_enabled
Revises: 0025_first_terminal_state
Create Date: 2026-12-14

(Revision id kept <=32 chars to fit alembic's version_num varchar(32) column.)

Adds ``erd_enabled`` to ``f2dc_projects``. When false, the catalog build skips the
ERD and the viewer hides its ERD sections. Existing projects keep the ERD on.
"""
from alembic import op
import sqlalchemy as sa

revision = "0026_f2dc_erd_enabled"
down_revision = "0025_first_terminal_state"
branch_labels = None
depends_on = None

SCHEMA = "control_plane"


def upgrade() -> None:
    op.add_column(
        "f2dc_projects",
        sa.Column("erd_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("f2dc_projects", "erd_enabled", schema=SCHEMA)
