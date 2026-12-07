"""Run Alembic migrations programmatically (used by the CLI and tests)."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory

from db.session import make_engine
from db.views import rebuild_views, views_current

REPO_ROOT = Path(__file__).resolve().parents[1]


def alembic_config(url: str) -> Config:
    """Alembic config pointing at this repo's migrations and the given database."""
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "db" / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    cfg.attributes["configure_logger"] = False
    return cfg


def is_at_head(url: str) -> bool:
    """True if the database schema matches the latest migration."""
    heads = set(ScriptDirectory.from_config(alembic_config(url)).get_heads())
    engine = make_engine(url)
    try:
        with engine.connect() as conn:
            current = set(MigrationContext.configure(conn).get_current_heads())
    finally:
        engine.dispose()
    return current == heads


def upgrade_to_head(url: str) -> bool:
    """Migrate the database to head. Returns True if anything changed."""
    if is_at_head(url):
        return False
    command.upgrade(alembic_config(url), "head")
    return True


def check_views(url: str) -> bool:
    """True if the database's views match ``db/views.sql`` (read-only connection)."""
    engine = make_engine(url, read_only=True)
    try:
        with engine.connect() as conn:
            return views_current(conn)
    finally:
        engine.dispose()


def ensure_views(url: str) -> bool:
    """Rebuild views if ``views.sql`` changed since they were created. True if rebuilt.

    Alembic only rebuilds views when it runs a migration, so an edit to
    ``views.sql`` alone would otherwise never reach an up-to-date database.
    """
    engine = make_engine(url)
    try:
        with engine.begin() as conn:
            if views_current(conn):
                return False
            rebuild_views(conn)
            return True
    finally:
        engine.dispose()
