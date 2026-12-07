"""Wipe synced and owner-entered data but keep every bank connection.

``sync.cli reset-data`` uses this to start the ledger over without touching
Plaid: institutions, Items and accounts stay (they map each Keychain access
token, stored under the Item's id, to its bank), so no Item is created or
removed and no Trial slot is used. Each Item's sync cursor is cleared, so the
next sync downloads everything Plaid has stored for it again, and investment
history is re-fetched because none is left.

Kept on purpose:
- ``institutions``, ``items`` (status, products, consent), ``accounts``.
- ``audit_log``: append-only (SQLite triggers refuse UPDATE/DELETE); it is the
  record of Claude's tool calls and is never wiped.

Lost for good: daily balance history (Plaid only reports today's balance) and
anything imported from CSV (re-import it).
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from db.models import (
    Alert,
    BalanceSnapshot,
    Base,
    CategoryRule,
    Holding,
    InvestmentTxn,
    Item,
    Obligation,
    ProfileFact,
    Security,
    SyncRun,
    Transaction,
    TransferLink,
)
from sync.backup import copy_database

# Deleted in this order (children before the rows they reference).
WIPED: tuple[type[Base], ...] = (
    TransferLink,
    Transaction,
    Holding,
    InvestmentTxn,
    Security,
    BalanceSnapshot,
    SyncRun,
    Alert,
    Obligation,
    ProfileFact,
    CategoryRule,
)


def _table(model: type[Base]) -> str:
    return str(model.__tablename__)


def row_counts(session: Session) -> dict[str, int]:
    """Rows that a reset would delete, per table (in deletion order)."""
    return {_table(m): session.scalar(select(func.count()).select_from(m)) or 0 for m in WIPED}


def reset_data(session: Session) -> dict[str, int]:
    """Delete every wiped table's rows and clear each Item's sync state.

    Runs in the caller's transaction (nothing is committed here). Returns the
    rows deleted per table.
    """
    counts = row_counts(session)
    # Superseded facts point at their replacement; drop the links first.
    session.execute(update(ProfileFact).values(superseded_by=None))
    for model in WIPED:
        session.execute(delete(model))
    session.execute(update(Item).values(transactions_cursor=None, last_synced_at=None))
    return counts


def backup(db_file: Path, dest_dir: Path, now: dt.datetime) -> Path:
    """Consistent copy of the SQLite file (``sqlite3`` backup API, safe with WAL)."""
    dest = dest_dir / f"{db_file.stem}-before-reset-{now:%Y%m%d-%H%M%S}.db"
    copy_database(db_file, dest)
    return dest
