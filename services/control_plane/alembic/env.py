"""Alembic environment.

Uses the synchronous psycopg2 DSN from ``Settings.db_dsn_sync`` so the
``alembic`` CLI can be invoked directly (``alembic upgrade head``) in
addition to the in-process upgrade at app startup.
"""
from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool
from sqlalchemy.engine import Connection

from app.config import settings
from app.db import Base
import app.models  # noqa: F401  -- registers all models on Base.metadata

config = context.config
config.set_main_option("sqlalchemy.url", settings.db_dsn_sync)

if config.config_file_name is not None:
    # ``disable_existing_loggers=False`` is essential when migrations run
    # inside the app (``lifespan()`` → ``command.upgrade``): the default
    # (True) disables every pre-existing logger (including
    # ``control_plane``) and swaps the root handler for alembic.ini's
    # plain console one — silently blacking out every boot log line
    # after the migration. The app re-installs its JSON logging chain in
    # ``app.main.lifespan`` right after the upgrade.
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_schemas=True,
        version_table_schema="control_plane",
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        include_schemas=True,
        version_table_schema="control_plane",
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        do_run_migrations(connection)


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
