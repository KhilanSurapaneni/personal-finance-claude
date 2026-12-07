"""Create and drop the read-side views defined in ``db/views.sql``.

Views are "replaceable objects": they are dropped before every Alembic run and
re-created from ``views.sql`` once the schema is at head. That keeps
``views.sql`` the single source of truth and lets SQLite batch migrations
rebuild tables without tripping over dependent views.
"""

from __future__ import annotations

import re
from pathlib import Path

from sqlalchemy import Connection, inspect, text

from common.ledger_rules import current_rules

VIEWS_SQL = Path(__file__).with_name("views.sql")

_COMMENT = re.compile(r"--[^\n]*")
_VIEW_NAME = re.compile(r"CREATE\s+VIEW\s+(\w+)", re.IGNORECASE)
# Placeholder in views.sql for "this institution is a P2P wallet", filled from
# the ledger rules config so a different wallet list rebuilds the views.
WALLET_MATCH = "__P2P_WALLET_MATCH__"


def view_statements(sql: str | None = None) -> list[str]:
    """Split ``views.sql`` into ``CREATE VIEW`` statements, in order, placeholders filled."""
    body = _COMMENT.sub("", sql if sql is not None else VIEWS_SQL.read_text())
    body = body.replace(WALLET_MATCH, current_rules().wallet_sql("inst.name"))
    return [stmt.strip() for stmt in re.split(r";\s*(?:\n|$)", body) if stmt.strip()]


def view_names(sql: str | None = None) -> list[str]:
    """Names of the views defined in ``views.sql``, in creation order."""
    names: list[str] = []
    for stmt in view_statements(sql):
        match = _VIEW_NAME.search(stmt)
        if match is None:
            raise ValueError(f"views.sql contains a non-view statement: {stmt[:60]!r}")
        names.append(match.group(1))
    return names


def drop_views(conn: Connection) -> None:
    """Drop every view in the database (reverse dependency order is not needed:
    dropping a view never fails because another view depends on it in SQLite,
    and Postgres gets CASCADE)."""
    cascade = " CASCADE" if conn.dialect.name == "postgresql" else ""
    for name in inspect(conn).get_view_names():
        conn.execute(text(f'DROP VIEW IF EXISTS "{name}"{cascade}'))


def create_views(conn: Connection) -> None:
    """Create all views from ``views.sql`` (call after ``drop_views``)."""
    view_names()  # validates the file contains only views
    for stmt in view_statements():
        conn.execute(text(stmt))


def _normalize(sql: str) -> str:
    return " ".join(sql.split()).rstrip(";").casefold()


def views_current(conn: Connection) -> bool:
    """True if the database's views match ``views.sql`` exactly.

    SQLite stores each view's ``CREATE VIEW`` text verbatim, so a whitespace-
    insensitive comparison detects any edit to ``views.sql``. Other backends
    (Postgres later) reformat view definitions; they are assumed current and
    rebuilt on every migration instead.
    """
    if conn.dialect.name != "sqlite":
        return True
    stored = conn.execute(
        text("SELECT sql FROM sqlite_master WHERE type = 'view' ORDER BY name")
    ).scalars()
    return sorted(_normalize(s) for s in stored) == sorted(_normalize(s) for s in view_statements())


def rebuild_views(conn: Connection) -> None:
    """Drop and re-create every view (one transaction on the caller's connection)."""
    drop_views(conn)
    create_views(conn)
