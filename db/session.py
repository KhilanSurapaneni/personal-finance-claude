"""Engine and session factories.

Two kinds of engine:
- **read-write** (``sync``): WAL journal, foreign keys on, busy timeout.
- **read-only** (``mcp_server``): opened with SQLite ``mode=ro`` and
  ``PRAGMA query_only``, so even a bug cannot write financial data (§7.3).
- **audit-only** (``mcp_server``): may INSERT into ``audit_log`` and read
  that one table, nothing else. SQLite has no roles, so this is enforced with
  SQLite's authorizer hook on every statement (``make_audit_engine``).
  ``profile_facts`` (Phase 3) will get the same treatment.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import Session, sessionmaker

from common.config import get_settings

BUSY_TIMEOUT_MS = 5000


def _is_sqlite(url: URL) -> bool:
    return url.get_backend_name() == "sqlite"


def _readonly_sqlite_url(url: URL) -> URL:
    """Rewrite ``sqlite:///path`` as a ``file:`` URI opened with ``mode=ro``."""
    if not url.database or url.database == ":memory:":
        raise ValueError("read-only engine needs a file-backed SQLite database")
    path = Path(url.database).resolve()
    return url.set(database=f"file:{path}", query={"mode": "ro", "uri": "true"})


def make_engine(url: str | URL | None = None, *, read_only: bool = False) -> Engine:
    """Create an engine for ``url`` (defaults to ``DATABASE_URL``)."""
    parsed = make_url(url or get_settings().database_url)
    if not _is_sqlite(parsed):
        # Postgres later: read-only is enforced by a DB role, not here.
        return create_engine(parsed)

    if read_only:
        parsed = _readonly_sqlite_url(parsed)
    engine = create_engine(parsed)

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_conn: Any, _record: Any) -> None:
        cur = dbapi_conn.cursor()
        try:
            cur.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
            cur.execute("PRAGMA foreign_keys = ON")
            if read_only:
                cur.execute("PRAGMA query_only = ON")
            else:
                cur.execute("PRAGMA journal_mode = WAL")
        finally:
            cur.close()

    return engine


AUDIT_TABLE = "audit_log"
_ALWAYS_OK = frozenset(
    {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_FUNCTION}
) | frozenset({getattr(sqlite3, "SQLITE_SAVEPOINT", 32)})


def _audit_only(action: int, arg1: str | None, *_: object) -> int:
    """SQLite authorizer: allow INSERT into / reads of ``audit_log`` only."""
    if action in _ALWAYS_OK:
        return sqlite3.SQLITE_OK
    if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_READ) and arg1 == AUDIT_TABLE:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def make_audit_engine(url: str | URL | None = None) -> Engine:
    """Engine whose connections can only append to ``audit_log`` (CLAUDE.md §7.3)."""
    parsed = make_url(url or get_settings().database_url)
    if not _is_sqlite(parsed):
        raise ValueError("audit engine: use a Postgres role with INSERT on audit_log only")
    engine = create_engine(parsed)

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_conn: Any, _record: Any) -> None:
        cur = dbapi_conn.cursor()
        try:
            cur.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        finally:
            cur.close()
        dbapi_conn.set_authorizer(_audit_only)  # after setup; applies to everything below

    return engine


PROFILE_TABLE = "profile_facts"
# Columns Claude's connection may change on an existing fact (reject, approve,
# reword, and the supersede step an approval makes). Never topic, subject,
# proposed_by, confidence or event_date.
_PROFILE_UPDATABLE = frozenset(
    {"status", "decided_at", "updated_at", "fact", "expires_at", "superseded_by", "approved_by"}
)
# TEMP triggers live only on this connection: the owner's CLI (a normal
# connection) can still renew, edit and add facts.
_PROFILE_GUARDS = (
    """CREATE TEMP TRIGGER claude_insert_pending_only
       BEFORE INSERT ON main.profile_facts
       WHEN NEW.status <> 'pending' OR NEW.proposed_by <> 'claude'
            OR NEW.superseded_by IS NOT NULL OR NEW.decided_at IS NOT NULL
            OR NEW.approved_by IS NOT NULL
       BEGIN SELECT RAISE(ABORT, 'Claude may only propose pending facts'); END""",
    # Claude may approve and reword when the owner
    # asks in chat; its approvals are always marked approved_by = 'claude'.
    # NULL-safe on purpose (IS, COALESCE): a NULL condition would skip the guard.
    """CREATE TEMP TRIGGER claude_update_allowed_only
       BEFORE UPDATE ON main.profile_facts
       WHEN NOT COALESCE((
            (NEW.status IS 'rejected' AND OLD.status IN ('pending', 'active')
             AND NEW.fact IS OLD.fact AND NEW.expires_at IS OLD.expires_at
             AND NEW.superseded_by IS OLD.superseded_by
             AND NEW.approved_by IS OLD.approved_by)
         OR (OLD.status IS 'pending' AND NEW.status IS 'active'
             AND NEW.approved_by IS 'claude' AND NEW.superseded_by IS NULL
             AND NEW.expires_at IS NOT NULL
             AND (OLD.expires_at IS NULL OR NEW.expires_at IS OLD.expires_at))
         OR (OLD.status IS 'active' AND NEW.status IS 'superseded'
             AND NEW.superseded_by IS NOT NULL
             AND NEW.fact IS OLD.fact AND NEW.expires_at IS OLD.expires_at
             AND NEW.approved_by IS OLD.approved_by)), 0)
       BEGIN SELECT RAISE(ABORT, 'Claude may only approve, reword or reject facts'); END""",
)


OBLIGATIONS_TABLE = "obligations"
# Phase 5: Claude may also edit obligations when
# the owner asks: amount, schedule, name, paid-from account, on/off. Never kind,
# source, payee, detection keys or the history columns detection maintains.
_OBLIGATION_UPDATABLE = frozenset(
    {
        "amount_cents",
        "amount_basis",
        "rrule",
        "due_date",
        "schedule_by_owner",
        "label",
        "status",
        "pay_from_account_id",
        "updated_at",
    }
)
# Which values: an edit is always owner-marked (so detection keeps it), signs
# follow the ledger (income negative), and only manual rows can be created.
_OBLIGATION_GUARDS = (
    """CREATE TEMP TRIGGER claude_obligation_insert
       BEFORE INSERT ON main.obligations
       WHEN NOT COALESCE((
            NEW.source IS 'manual' AND NEW.status IS 'active'
            AND NEW.schedule_by_owner IS 1 AND NEW.merchant IS NULL
            AND NEW.last_seen IS NULL AND NEW.evidence_count IS NULL
            AND NEW.last_detected_at IS NULL
            AND ((NEW.kind IN ('rent', 'tuition', 'bill') AND NEW.amount_cents > 0
                  AND NEW.amount_basis IS 'owner' AND NEW.detect_key IS NULL)
              OR (NEW.kind IS 'income' AND NEW.amount_cents < 0
                  AND NEW.amount_basis IS 'owner' AND NEW.detect_key IS NULL)
              OR (NEW.kind IS 'card_statement' AND NEW.amount_cents >= 0
                  AND NEW.amount_basis IS 'current_balance'
                  AND NEW.detect_key IS 'card:' || NEW.account_id))), 0)
       BEGIN SELECT RAISE(ABORT, 'Claude may only add a bill, income or card due day'); END""",
    """CREATE TEMP TRIGGER claude_obligation_update
       BEFORE UPDATE ON main.obligations
       WHEN NOT COALESCE((
            NEW.status IN ('active', 'off')
            AND (NEW.amount_cents IS OLD.amount_cents OR NEW.amount_basis IS 'owner')
            AND ((NEW.rrule IS OLD.rrule AND NEW.due_date IS OLD.due_date)
                 OR NEW.schedule_by_owner IS 1)
            AND (NEW.amount_basis IS OLD.amount_basis OR NEW.amount_basis IS 'owner'
                 OR NEW.amount_cents IS OLD.amount_cents)
            AND (OLD.kind IS NOT 'income' OR NEW.amount_cents < 0)
            AND (OLD.kind IS 'income' OR NEW.amount_cents >= 0)), 0)
       BEGIN SELECT RAISE(ABORT, 'Claude may only make owner-marked edits'); END""",
)


# Phase 5 (chunk 35): transfer decisions when the owner asks. Claude may confirm
# an automatic link, pair two sides, mark transactions "not a transfer", undo
# its own decisions, and ask the sync daemon to re-run the rules. It never
# touches the owner's own decisions, and never writes ``transactions``.
_TRANSFER_GUARDS = (
    """CREATE TEMP TRIGGER claude_link_insert
       BEFORE INSERT ON main.transfer_links
       WHEN NOT COALESCE((
            NEW.rule IS 'manual' AND NEW.decided_by IS 'claude' AND NEW.confirmed IS 1
            AND NEW.in_txn_id IS NOT NULL AND NEW.decided_at IS NOT NULL), 0)
       BEGIN SELECT RAISE(ABORT, 'Claude may only add its own manual pairs'); END""",
    """CREATE TEMP TRIGGER claude_link_update
       BEFORE UPDATE ON main.transfer_links
       WHEN NOT COALESCE((
            OLD.rule IS NOT 'manual'
            AND ((OLD.decided_by IS NULL AND NEW.decided_by IS 'claude'
                  AND NEW.decided_at IS NOT NULL AND NEW.confirmed IS 1)
              OR (OLD.decided_by IS 'claude' AND NEW.decided_by IS NULL
                  AND NEW.decided_at IS NULL))), 0)
       BEGIN SELECT RAISE(ABORT, 'Claude may only confirm links or undo its own'); END""",
    """CREATE TEMP TRIGGER claude_link_delete
       BEFORE DELETE ON main.transfer_links
       WHEN OLD.decided_by IS 'owner' OR (OLD.rule IS 'manual' AND OLD.decided_by IS NOT 'claude')
       BEGIN SELECT RAISE(ABORT, 'the owner decided this transfer'); END""",
    """CREATE TEMP TRIGGER claude_exclusion_insert
       BEFORE INSERT ON main.transfer_exclusions
       WHEN NEW.decided_by IS NOT 'claude'
       BEGIN SELECT RAISE(ABORT, 'Claude may only add its own decisions'); END""",
    """CREATE TEMP TRIGGER claude_exclusion_delete
       BEFORE DELETE ON main.transfer_exclusions
       WHEN OLD.decided_by IS NOT 'claude'
       BEGIN SELECT RAISE(ABORT, 'the owner decided this transfer'); END""",
    """CREATE TEMP TRIGGER claude_rules_request
       BEFORE INSERT ON main.rules_requests
       WHEN NEW.requested_by IS NOT 'claude' OR NEW.done_at IS NOT NULL
       BEGIN SELECT RAISE(ABORT, 'Claude may only ask for a rules run'); END""",
)

# Tables an edit has to look at (a card's balance owed, that an account exists).
_CLAUDE_READABLE = frozenset({"accounts", "balance_snapshots"})
# Columns of other tables an edit may read: a transfer decision checks amounts,
# dates and accounts, never names or memos.
_CLAUDE_READABLE_COLUMNS: dict[str, frozenset[str]] = {
    "transactions": frozenset({"id", "account_id", "amount_cents", "date", "removed_at"}),
}
# Tables Claude's writer may change, and which columns of existing rows.
_CLAUDE_WRITABLE: dict[str, frozenset[str]] = {
    PROFILE_TABLE: _PROFILE_UPDATABLE,
    OBLIGATIONS_TABLE: _OBLIGATION_UPDATABLE,
    "transfer_links": frozenset({"decided_by", "decided_at", "confirmed", "updated_at"}),
    "transfer_exclusions": frozenset(),
    "rules_requests": frozenset(),
}
# Tables where Claude may delete rows (its own decisions, or automatic guesses
# it replaces with a pair); the triggers above protect the owner's.
_CLAUDE_DELETABLE = frozenset({"transfer_links", "transfer_exclusions"})


def _authorizer(
    readable: frozenset[str],
    readable_columns: dict[str, frozenset[str]],
    writable: dict[str, frozenset[str]],
    deletable: frozenset[str] = frozenset(),
    insertable: frozenset[str] | None = None,
) -> Callable[..., int]:
    """A SQLite authorizer: which tables (and columns) a narrow writer may touch.

    Reads: ``readable`` and ``writable`` tables, and the listed columns of others
    (a bare table reference such as ``count(*)`` is denied). Writes: INSERT
    into ``insertable`` (default: every writable table), UPDATE of the listed
    columns, DELETE from ``deletable``. Everything else is denied.
    """
    inserts = frozenset(writable) if insertable is None else insertable

    def check(action: int, arg1: str | None, arg2: str | None, *_: object) -> int:
        if action in _ALWAYS_OK:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ:
            if arg1 in readable or arg1 in writable:
                return sqlite3.SQLITE_OK
            if arg2 in readable_columns.get(arg1 or "", ()):
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY
        if arg1 is None:
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_INSERT and arg1 in inserts:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_UPDATE and arg2 in writable.get(arg1, ()):
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_DELETE and arg1 in deletable:
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    return check


_claude_writer = _authorizer(
    _CLAUDE_READABLE, _CLAUDE_READABLE_COLUMNS, _CLAUDE_WRITABLE, _CLAUDE_DELETABLE
)


def _guarded_engine(url: str | URL | None, guards: tuple[str, ...], authorizer: Any) -> Engine:
    parsed = make_url(url or get_settings().database_url)
    if not _is_sqlite(parsed):
        raise ValueError("narrow writers need SQLite here; use a limited Postgres role instead")
    engine = create_engine(parsed)

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_conn: Any, _record: Any) -> None:
        cur = dbapi_conn.cursor()
        try:
            cur.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
            cur.execute("PRAGMA foreign_keys = ON")
            for sql in guards:
                cur.execute(sql)
        finally:
            cur.close()
        dbapi_conn.set_authorizer(authorizer)  # after setup; applies to everything below

    return engine


def make_profile_engine(url: str | URL | None = None) -> Engine:
    """Claude's only write path (CLAUDE.md §7.3, §7.4).

    Can insert *pending* facts proposed by Claude, approve them (marked
    ``approved_by = 'claude'``), supersede the older version, and mark facts
    rejected; and (Phase 5) make owner-marked edits to obligations and its own
    transfer decisions (never the owner's, never ``transactions``). Nothing
    else, in any table. Enforced by an authorizer (which tables and columns)
    plus connection-local triggers (which values).
    """
    return _guarded_engine(
        url, (*_PROFILE_GUARDS, *_OBLIGATION_GUARDS, *_TRANSFER_GUARDS), _claude_writer
    )


# --- the dashboard's writer (Phase 5, chunk 37) ---------------------------------------
# The owner's own actions from the dashboard: approve or reject facts, and
# transfer decisions. Approvals are approved_by = 'owner'; decisions are the
# owner's (so they may change any decision); every action is audit-logged
# (caller 'dashboard'). Nothing else: no obligations, no transactions.
_DASHBOARD_FACT_UPDATABLE = frozenset(
    {"status", "decided_at", "updated_at", "expires_at", "superseded_by", "approved_by"}
)
_DASHBOARD_GUARDS = (
    """CREATE TEMP TRIGGER dashboard_fact_update
       BEFORE UPDATE ON main.profile_facts
       WHEN NOT COALESCE((
            (NEW.status IS 'rejected' AND OLD.status IN ('pending', 'active')
             AND NEW.expires_at IS OLD.expires_at AND NEW.superseded_by IS OLD.superseded_by
             AND NEW.approved_by IS OLD.approved_by)
         OR (OLD.status IS 'pending' AND NEW.status IS 'active'
             AND NEW.approved_by IS 'owner' AND NEW.superseded_by IS NULL
             AND NEW.expires_at IS NOT NULL
             AND (OLD.expires_at IS NULL OR NEW.expires_at IS OLD.expires_at))
         OR (OLD.status IS 'active' AND NEW.status IS 'superseded'
             AND NEW.superseded_by IS NOT NULL AND NEW.expires_at IS OLD.expires_at
             AND NEW.approved_by IS OLD.approved_by)), 0)
       BEGIN SELECT RAISE(ABORT, 'the dashboard may only approve or reject facts'); END""",
    """CREATE TEMP TRIGGER dashboard_link_insert
       BEFORE INSERT ON main.transfer_links
       WHEN NOT COALESCE((
            NEW.rule IS 'manual' AND NEW.decided_by IS 'owner' AND NEW.confirmed IS 1
            AND NEW.in_txn_id IS NOT NULL AND NEW.decided_at IS NOT NULL), 0)
       BEGIN SELECT RAISE(ABORT, 'the dashboard may only add the owner''s pairs'); END""",
    """CREATE TEMP TRIGGER dashboard_link_update
       BEFORE UPDATE ON main.transfer_links
       WHEN NOT COALESCE((
            OLD.rule IS NOT 'manual'
            AND ((OLD.decided_by IS NULL AND NEW.decided_by IS 'owner'
                  AND NEW.decided_at IS NOT NULL AND NEW.confirmed IS 1)
              OR (OLD.decided_by IS NOT NULL AND NEW.decided_by IS NULL
                  AND NEW.decided_at IS NULL))), 0)
       BEGIN SELECT RAISE(ABORT, 'the dashboard may only confirm or undo links'); END""",
    """CREATE TEMP TRIGGER dashboard_exclusion_insert
       BEFORE INSERT ON main.transfer_exclusions
       WHEN NEW.decided_by IS NOT 'owner'
       BEGIN SELECT RAISE(ABORT, 'dashboard decisions are the owner''s'); END""",
    """CREATE TEMP TRIGGER dashboard_rules_request
       BEFORE INSERT ON main.rules_requests
       WHEN NEW.requested_by IS NOT 'owner' OR NEW.done_at IS NOT NULL
       BEGIN SELECT RAISE(ABORT, 'the dashboard may only ask for a rules run'); END""",
    """CREATE TEMP TRIGGER dashboard_audit_insert
       BEFORE INSERT ON main.audit_log
       WHEN NEW.caller IS NOT 'dashboard'
       BEGIN SELECT RAISE(ABORT, 'dashboard audit rows are caller dashboard'); END""",
)
_DASHBOARD_WRITABLE: dict[str, frozenset[str]] = {
    PROFILE_TABLE: _DASHBOARD_FACT_UPDATABLE,
    "transfer_links": frozenset({"decided_by", "decided_at", "confirmed", "updated_at"}),
    "transfer_exclusions": frozenset(),
    "rules_requests": frozenset(),
    AUDIT_TABLE: frozenset(),
}
_dashboard_writer = _authorizer(
    frozenset({"accounts"}),
    _CLAUDE_READABLE_COLUMNS,
    _DASHBOARD_WRITABLE,
    deletable=frozenset({"transfer_links", "transfer_exclusions"}),
    insertable=frozenset({"transfer_links", "transfer_exclusions", "rules_requests", AUDIT_TABLE}),
)


def make_dashboard_engine(url: str | URL | None = None) -> Engine:
    """The dashboard's only write path: fact status and transfer decisions (§13, Phase 5).

    Reads still go through the read-only engine; this one is used only by the
    ``POST`` actions. Enforced like Claude's writer (authorizer + TEMP triggers).
    """
    return _guarded_engine(url, _DASHBOARD_GUARDS, _dashboard_writer)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Session factory bound to ``engine``."""
    return sessionmaker(bind=engine, expire_on_commit=False)


@lru_cache(maxsize=2)
def get_engine(*, read_only: bool = False) -> Engine:
    """Process-wide cached engine for the configured database."""
    return make_engine(read_only=read_only)


@contextmanager
def session_scope(engine: Engine | None = None) -> Iterator[Session]:
    """Transactional scope: commit on success, roll back on any error."""
    factory = make_session_factory(engine or get_engine())
    session = factory()
    try:
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()
