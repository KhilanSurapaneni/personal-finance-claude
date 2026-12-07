"""Accounts + sync health (CLAUDE.md §13.4): balances, each bank's status and the fix.

View only: when a connection needs the owner, the screen shows the exact CLI
command to run on the Mac (``sync.cli relink ID``); the API never acts.
Error codes are Plaid's short codes; no tokens or Plaid IDs are included.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from common.text import clean
from db import backups
from db.models import SyncRun
from db.queries import status

LIABILITY_TYPES = frozenset({"credit", "loan"})


def _iso(value: dt.datetime | None, now: dt.datetime) -> str | None:
    return None if value is None else value.astimezone(now.tzinfo).isoformat(timespec="minutes")


def _last_runs(session: Session) -> dict[int, SyncRun]:
    latest: dict[int, SyncRun] = {}
    for run in session.scalars(select(SyncRun).order_by(SyncRun.started_at)):
        latest[run.item_id] = run  # later runs overwrite earlier ones
    return latest


def backup_payload(db_file: Path | None, now: dt.datetime) -> dict[str, Any]:
    """The last nightly backup and whether it's overdue (no paths: they name the owner)."""
    info = backups.summary(db_file, now)
    last = info["last_at"]
    return {
        "supported": info["supported"],
        "last_at": last.isoformat(timespec="minutes") if isinstance(last, dt.datetime) else None,
        "count": info["count"],
        "stale": info["stale"],
        "command": "uv run python -m sync.cli backup",
    }


def accounts_payload(
    session: Session, now: dt.datetime, db_file: Path | None = None
) -> dict[str, Any]:
    """Every visible account with its latest balance, each connection's health, the backup."""
    rows = status.accounts(session)
    per_item: dict[int, int] = defaultdict(int)
    for r in rows:
        per_item[r["item_id"]] += 1
    runs = _last_runs(session)
    connections = []
    for item in status.item_health(session):
        fix = status.connection_fix(item, now)
        run = runs.get(item.item_id)
        connections.append(
            {
                "item_id": item.item_id,
                "institution": item.institution,
                "status": item.status,
                "source": item.source,
                "accounts": per_item.get(item.item_id, 0),
                "last_synced_at": _iso(item.last_synced_at, now),
                "last_error": item.last_error,
                "consent_expires_on": None
                if item.consent_expires_at is None
                else item.consent_expires_at.astimezone(now.tzinfo).date().isoformat(),
                "data_through": None
                if item.data_through is None
                else item.data_through.isoformat(),
                "last_run": None
                if run is None
                else {
                    "started_at": _iso(run.started_at, now),
                    "finished_at": _iso(run.finished_at, now),
                    "added": run.added,
                    "modified": run.modified,
                    "removed": run.removed,
                    "error": run.error,
                },
                "fix": None
                if fix is None
                else {"kind": fix.kind, "message": fix.message, "command": fix.command},
            }
        )
    return {
        "accounts": [
            {
                "id": r["id"],
                "item_id": r["item_id"],
                "name": clean(r["name"]),
                "mask": r["mask"],
                "type": r["type"],
                "subtype": r["subtype"],
                "institution": r["institution"],
                "balance_date": None if r["balance_date"] is None else str(r["balance_date"]),
                "current_cents": r["current_cents"],
                "available_cents": r["available_cents"],
                "limit_cents": r["limit_cents"],
                "is_liability": r["type"] in LIABILITY_TYPES,
            }
            for r in rows
        ],
        "connections": connections,
        "backup": backup_payload(db_file, now),
    }
