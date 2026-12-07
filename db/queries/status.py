"""Freshness, data-quality, accounts and net-worth queries.

All functions take a (read-only) session and plain values; "now"/"today" are
passed in by the caller in the owner's time zone. Amounts are integer cents
with Plaid's sign (positive = money out / owed).
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

STALE_AFTER = dt.timedelta(hours=24)
CONSENT_WARNING = dt.timedelta(days=14)
# Plaid no longer recognizes these Items: they must be linked again (uses a slot).
GONE_CODES = frozenset({"ITEM_NOT_FOUND", "INVALID_ACCESS_TOKEN"})


def _rows(session: Session, sql: str, **params: Any) -> list[dict[str, Any]]:
    return [dict(r._mapping) for r in session.execute(text(sql), params)]


def _aware(value: Any) -> dt.datetime | None:
    """SQLite returns timestamps as text through raw SQL; parse to aware UTC."""
    if value is None:
        return None
    parsed = value if isinstance(value, dt.datetime) else dt.datetime.fromisoformat(str(value))
    return parsed.replace(tzinfo=dt.UTC) if parsed.tzinfo is None else parsed


@dataclass(frozen=True)
class ItemHealth:
    """One linked institution's sync state."""

    item_id: int
    institution: str
    status: str
    last_synced_at: dt.datetime | None
    last_error: str | None
    source: str = "plaid"  # "csv": imported from a file, not synced
    data_through: dt.date | None = None  # latest transaction date (CSV items)
    consent_expires_at: dt.datetime | None = None


def item_health(session: Session) -> list[ItemHealth]:
    """Every non-revoked Item."""
    return [
        ItemHealth(
            item_id=r["id"],
            institution=r["name"],
            status=r["status"],
            last_synced_at=_aware(r["last_synced_at"]),
            last_error=r["last_error"],
            source=r["source"],
            data_through=dt.date.fromisoformat(str(r["data_through"])[:10])
            if r["data_through"]
            else None,
            consent_expires_at=_aware(r["consent_expires_at"]),
        )
        for r in _rows(
            session,
            """
            SELECT i.id, inst.name, i.status, i.last_synced_at, i.last_error, i.source,
                   i.consent_expires_at,
                   (SELECT MAX(t.date) FROM transactions t JOIN accounts a ON a.id = t.account_id
                    WHERE a.item_id = i.id AND t.removed_at IS NULL) AS data_through
            FROM items i JOIN institutions inst ON inst.id = i.institution_id
            WHERE i.status <> 'revoked'
            ORDER BY i.id
            """,
        )
    ]


RELINK_NOTICE = dt.timedelta(days=30)  # same window as `sync.cli items`


@dataclass(frozen=True)
class ConnectionFix:
    """What the owner should do about one connection, with the exact command."""

    kind: str  # relink | gone | consent | import
    message: str
    command: str | None


def connection_fix(item: ItemHealth, now: dt.datetime) -> ConnectionFix | None:
    """The owner's next step for an Item, or None when it's healthy."""
    if item.source == "csv":
        return ConnectionFix(
            "import",
            "Imported from a CSV file; export a new one from Wallet to bring it up to date.",
            "uv run python -m sync.cli import-apple-card <file.csv>",
        )
    relink = f"uv run python -m sync.cli relink {item.item_id}"
    if item.status == "needs_attention" and item.last_error in GONE_CODES:
        return ConnectionFix(
            "gone",
            "Plaid no longer has this connection. Linking it again uses a new plan slot.",
            None,
        )
    if item.status == "needs_attention":
        return ConnectionFix("relink", "Sign in to the bank again (same connection).", relink)
    if item.consent_expires_at is not None and item.consent_expires_at - now <= RELINK_NOTICE:
        day = item.consent_expires_at.astimezone(now.tzinfo).date().isoformat()
        return ConnectionFix(
            "consent", f"Bank consent expires {day}; renew it before then.", relink
        )
    return None


def as_of(items: list[ItemHealth]) -> dt.datetime | None:
    """Oldest last-successful-sync across Plaid Items (CSV imports are noted separately)."""
    times = [i.last_synced_at for i in items if i.source == "plaid"]
    if not times or any(t is None for t in times):
        return None
    return min(t for t in times if t is not None)


def data_quality(session: Session, now: dt.datetime) -> list[str]:
    """Human-readable caveats Claude must mention when relevant."""
    notes: list[str] = []
    items = item_health(session)
    if not items:
        notes.append("No institutions are linked yet; there is no data.")
    for i in items:
        if i.source == "csv":
            through = i.data_through.isoformat() if i.data_through else "nothing yet"
            notes.append(
                f"{i.institution} is imported from a CSV file, not synced: its transactions run "
                f"through {through}, and anything newer is missing until the next import."
            )
            continue
        if i.status == "needs_attention" and i.last_error in GONE_CODES:
            notes.append(
                f"{i.institution}'s connection no longer exists at Plaid ({i.last_error}); its "
                "data stops at the last sync until the owner links it again."
            )
        elif i.status == "needs_attention":
            notes.append(
                f"{i.institution} needs the owner to sign in again ({i.last_error or 'error'}); "
                f"its data may be out of date. Fix: `sync.cli relink {i.item_id}`."
            )
        elif i.last_synced_at is None and i.last_error:
            notes.append(f"{i.institution} has never synced successfully ({i.last_error}).")
        elif i.last_synced_at is None:
            notes.append(
                f"{i.institution} hasn't synced yet; its data appears after the first sync."
            )
        else:
            if i.last_error:
                notes.append(
                    f"{i.institution}'s last sync attempt failed ({i.last_error}), usually a "
                    "temporary bank or Plaid problem; the next scheduled sync retries."
                )
            if now - i.last_synced_at > STALE_AFTER:
                hours = int((now - i.last_synced_at).total_seconds() // 3600)
                notes.append(f"{i.institution} last synced {hours} hours ago.")
        if (
            i.status != "needs_attention"
            and i.consent_expires_at is not None
            and i.consent_expires_at - now <= CONSENT_WARNING
        ):
            notes.append(
                f"{i.institution}'s data-sharing consent expires on "
                f"{i.consent_expires_at.date().isoformat()}; after that it stops syncing until "
                f"the owner reconnects it (`sync.cli relink {i.item_id}`)."
            )
    notes += alert_notes(session)
    unconfirmed = session.execute(
        text("SELECT COUNT(*) FROM transfer_links WHERE confirmed = FALSE")
    ).scalar_one()
    if unconfirmed:
        notes.append(
            f"{unconfirmed} transactions are treated as transfers without a matching other side "
            "(unconfirmed); they are excluded from spend and income."
        )
    unclassified = session.execute(
        text("SELECT COUNT(*) FROM v_ledger_all WHERE is_unclassified")
    ).scalar_one()
    if unclassified:
        notes.append(f"{unclassified} transactions have not been categorized yet.")
    return notes


def _usd(cents: int) -> str:
    return f"{'-' if cents < 0 else ''}${abs(cents) / 100:,.2f}"


def alert_notes(session: Session) -> list[str]:
    """Open reconciliation / ledger-invariant alerts as plain sentences."""
    out: list[str] = []
    for type_, payload_json in session.execute(
        text("SELECT type, payload_json FROM alerts WHERE dismissed_at IS NULL ORDER BY id")
    ):
        try:
            p = json.loads(payload_json)
        except ValueError:
            continue
        if type_ == "reconcile_drift":
            mask = f" (••{p['mask']})" if p.get("mask") else ""
            out.append(
                f"{p['institution']} {p['account']}{mask}: between {p['start']} and {p['end']} "
                f"the reported balance changed by {_usd(p['balance_change_cents'])}, but its "
                f"transactions account for {_usd(p['txn_change_cents'])} "
                f"({_usd(p['drift_cents'])} unexplained). Transactions may be missing or "
                "duplicated, so totals involving this account may be off."
            )
        elif type_ == "ledger_invariant":
            out.append(
                f"An internal ledger check failed ({p.get('count', '?')} problems with transfer "
                "links); spend, income and transfer totals may be wrong until it's fixed."
            )
    return out


def accounts(session: Session) -> list[dict[str, Any]]:
    """Visible accounts with their latest balance snapshot and Item status."""
    return _rows(
        session,
        """
        SELECT a.id, a.item_id, COALESCE(a.display_name, a.name) AS name, a.mask, a.type,
               a.subtype,
               inst.name AS institution,
               i.status AS item_status, i.last_synced_at,
               s.date AS balance_date, s.current_cents, s.available_cents, s.limit_cents
        FROM accounts a
        JOIN items i           ON i.id = a.item_id
        JOIN institutions inst ON inst.id = i.institution_id
        LEFT JOIN balance_snapshots s
               ON s.account_id = a.id
              AND s.date = (SELECT MAX(s2.date) FROM balance_snapshots s2
                            WHERE s2.account_id = a.id)
        WHERE a.is_hidden = FALSE AND i.status <> 'revoked'
        ORDER BY inst.name, a.type, name
        """,
    )


def latest_net_worth(session: Session) -> dict[str, Any] | None:
    """Most recent row of ``v_net_worth_daily``."""
    rows = _rows(session, "SELECT * FROM v_net_worth_daily ORDER BY date DESC LIMIT 1")
    return rows[0] if rows else None


def net_worth_rows(session: Session, since: dt.date) -> list[dict[str, Any]]:
    """Rows of ``v_net_worth_daily`` from ``since`` on, oldest first."""
    return _rows(
        session,
        "SELECT * FROM v_net_worth_daily WHERE date >= :since ORDER BY date",
        since=since.isoformat(),
    )


def net_worth_month_ends(session: Session, since: dt.date) -> list[dict[str, Any]]:
    """Last available ``v_net_worth_daily`` row in each month from ``since`` on."""
    rows = net_worth_rows(session, since)
    by_month: dict[str, dict[str, Any]] = {}
    for r in rows:
        by_month[str(r["date"])[:7]] = r  # later dates overwrite earlier ones
    return [dict(r, month=m) for m, r in by_month.items()]
