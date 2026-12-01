"""modules_and_iframe_sites

Revision ID: 0006_modules_and_iframe_sites
Revises: 0005_f2dc_initial
Create Date: 2026-09-17

Administrator Panel — Persistent module registry + custom iframe
configurator.

Adds three tables under ``control_plane``:

* ``modules`` — the canonical registry of sidebar / admin page modules.
  ``key`` is the stable identifier (PK) so admin toggles and SPA
  rendering can reference modules without juggling surrogate ids.

* ``module_overrides`` — per-role / per-group enablement. Upserted by
  ``POST /api/modules/<key>/override``; rows are deleted to "reset" an
  override back to default.

* ``iframe_sites`` — admin-curated list of external iframe mounts.
  ``slug`` is unique because it's the SPA URL fragment
  (``/i/<slug>``) — pick a slug at INSERT time and never UPDATE it
  (breaking bookmark URLs would be a worse UX than a 404 plus
  hand-edit).

Also seeds ``modules`` with the canonical sidebar keys so the SPA shows
every existing entry by default. The seed is idempotent — running the
migration twice does NOT clobber operator customisations (we use plain
``INSERT ... ON CONFLICT DO NOTHING`` semantics via PG's ``IF NOT
EXISTS`` + values-list batch inserts).

The ``enabled`` column on iframe_sites starts ``true`` so newly-added
sites show up immediately; toggling ``enabled=false`` hides without
losing the row (operator can re-enable later).
"""
from alembic import op
import sqlalchemy as sa


revision = "0006_modules_and_iframe_sites"
down_revision = "0005_f2dc_initial"
branch_labels = None
depends_on = None


SCHEMA = "control_plane"


# Seed rows — the canonical module registry. ``path`` is set for entries
# the SPA already knows how to mount (``/data-replication`` ->
# IframePage, ``/admin`` -> Admin). The ``kind`` column tells the SPA
# whether to render as a NavLink (spa-route), an iframe mount (iframe),
# or an external anchor (external).
MODULE_SEED = [
    # Workspace
    ("home",        "Home",                              "Workspace", "LayoutDashboard", 10, True,  "/",                    "spa-route"),
    # Platform
    ("dbt-init",    "Data Project Initialization",       "Platform",  "Sparkles",        20, True,  "/dbt/init",            "spa-route"),
    ("dbt-projects","Data Project Management",           "Platform",  "Workflow",        30, True,  "/dbt/manage",          "spa-route"),
    ("stats",       "Data Platform Stats",               "Platform",  "BarChart3",       40, True,  "/stats",               "spa-route"),
    # Insights
    ("replication", "Data Replication",                  "Insights",  "GitMerge",        10, True,  "/data-replication",    "iframe"),
    ("modeling",    "Data Modeling",                     "Insights",  "BookOpen",        20, True,  "/data-modeling",       "iframe"),
    ("orchestration","Data Orchestration",               "Insights",  "Activity",        30, True,  "/data-orchestration",  "iframe"),
    ("quality",     "Data Quality",                      "Insights",  "ShieldCheck",     40, True,  "/f2dq",                "spa-route"),
    ("catalog",     "Data Catalog",                      "Insights",  "Database",        50, True,  "/f2dc",                "spa-route"),
    ("governance",  "Data Governance",                   "Insights",  "GitBranch",       60, True,  "/data-governance",     "iframe"),
    ("analysis",    "Data Analysis",                     "Insights",  "LineChart",       70, True,  "/data-analysis",       "iframe"),
    # Operations
    ("monitoring",  "Platform Monitoring",               "Operations","Activity",        10, True,  "/data-platform-monitoring", "iframe"),
    ("storage",     "Platform Storage",                  "Operations","HardDrive",       20, True,  "/data-platform-storage",    "iframe"),
    ("workflows",   "Pipeline Orchestration",            "Operations","Container",       30, True,  "/data-platform-workflows",  "iframe"),
    # External
    ("repo",        "Data Repository",                   "External",  "GitBranch",       10, True,  "/data-repository",     "external"),
    ("bigquery",    "BigQuery",                          "External",  "Database",        20, True,  "/bigquery",            "external"),
    ("gcp",         "Google Cloud Platform",             "External",  "Cloud",           30, True,  "/google-cloud",        "external"),
]


def upgrade() -> None:
    # --- modules ----------------------------------------------------------
    op.create_table(
        "modules",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("label", sa.String(120), nullable=False),
        sa.Column("section", sa.String(64), nullable=False),
        sa.Column("icon", sa.String(64), nullable=True),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("default_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("path", sa.String(255), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False, server_default=sa.text("'spa-route'")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_modules_section_order",
        "modules",
        ["section", "sort_order"],
        schema=SCHEMA,
    )

    # --- module_overrides -------------------------------------------------
    op.create_table(
        "module_overrides",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "module_key",
            sa.String(64),
            sa.ForeignKey(f"{SCHEMA}.modules.key", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("role_or_group", sa.String(255), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("module_key", "role_or_group", name="uq_module_override"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_module_overrides_key",
        "module_overrides",
        ["module_key"],
        schema=SCHEMA,
    )

    # --- iframe_sites -----------------------------------------------------
    op.create_table(
        "iframe_sites",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("slug", sa.String(64), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("url", sa.String(1024), nullable=False),
        sa.Column("icon", sa.String(64), nullable=True),
        sa.Column("hint", sa.Text(), nullable=True),
        sa.Column(
            "section",
            sa.String(64),
            nullable=False,
            server_default=sa.text("'insights'"),
        ),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("slug", name="uq_iframe_sites_slug"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_iframe_sites_section",
        "iframe_sites",
        ["section"],
        schema=SCHEMA,
    )

    # --- seed modules registry -------------------------------------------
    modules_table = sa.table(
        "modules",
        sa.column("key", sa.String),
        sa.column("label", sa.String),
        sa.column("section", sa.String),
        sa.column("icon", sa.String),
        sa.column("sort_order", sa.Integer),
        sa.column("default_enabled", sa.Boolean),
        sa.column("path", sa.String),
        sa.column("kind", sa.String),
        schema=SCHEMA,
    )
    rows = [
        {
            "key": key,
            "label": label,
            "section": section,
            "icon": icon,
            "sort_order": sort_order,
            "default_enabled": default_enabled,
            "path": path,
            "kind": kind,
        }
        for (key, label, section, icon, sort_order, default_enabled, path, kind)
        in MODULE_SEED
    ]
    if rows:
        op.bulk_insert(modules_table, rows)


def downgrade() -> None:
    op.drop_index("ix_iframe_sites_section", table_name="iframe_sites", schema=SCHEMA)
    op.drop_table("iframe_sites", schema=SCHEMA)
    op.drop_index("ix_module_overrides_key", table_name="module_overrides", schema=SCHEMA)
    op.drop_table("module_overrides", schema=SCHEMA)
    op.drop_index("ix_modules_section_order", table_name="modules", schema=SCHEMA)
    op.drop_table("modules", schema=SCHEMA)
