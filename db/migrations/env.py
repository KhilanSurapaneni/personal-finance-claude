"""Alembic environment.

- URL: ``sqlalchemy.url`` from the Alembic config if set (tests do this),
  otherwise ``DATABASE_URL`` from settings.
- SQLite uses batch mode so ALTERs work.
- Views are replaceable objects: dropped before migrating and re-created from
  ``db/views.sql`` when the database ends up at head (see ``db/views.py``).
"""

from __future__ import annotations

import logging
from logging.config import fileConfig

from alembic import context
from alembic.script import ScriptDirectory
from sqlalchemy import Connection

from common.config import get_settings
from db.models import Base
from db.session import make_engine
from db.views import create_views, drop_views

config = context.config
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

log = logging.getLogger("alembic.env")
target_metadata = Base.metadata


def _url() -> str:
    return config.get_main_option("sqlalchemy.url") or get_settings().database_url


def _configure(conn: Connection) -> None:
    context.configure(
        connection=conn,
        target_metadata=target_metadata,
        render_as_batch=conn.dialect.name == "sqlite",
        compare_type=True,
    )


def run_migrations_offline() -> None:
    """Emit SQL to stdout without a DB connection (views are not included)."""
    context.configure(
        url=_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations against the database, rebuilding views around them."""
    engine = make_engine(_url())
    heads = set(ScriptDirectory.from_config(config).get_heads())
    with engine.connect() as conn:
        _configure(conn)
        with context.begin_transaction():
            drop_views(conn)
            context.run_migrations()
            current = set(context.get_context().get_current_heads())
            if current == heads:
                create_views(conn)
            else:
                log.warning("Database not at head (%s); views left dropped.", current or "base")
        conn.commit()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
