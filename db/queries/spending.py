"""Spending figures shared by Claude's tools and the dashboard (CLAUDE.md §8.2, §13.4).

Monthly spend by Plaid category (the dashboard's Spending screen; the same
definition as ``cash_flow`` and ``spending_by_category``) and active recurring
charges with their next expected date (``recurring_charges``), plus the
subscription watch: new, repriced and stopped monthly charges.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from dataclasses import dataclass
from itertools import pairwise
from typing import Any

from sqlalchemy.orm import Session

from common.config import add_months, month_start
from db.queries import ledger, overview
from db.queries.status import _rows

RECURRING_ACTIVE_DAYS = 45


@dataclass(frozen=True)
class MonthSpend:
    month: str  # YYYY-MM
    start: dt.date
    end: dt.date  # month end, or today for the current month
    partial: bool
    breakdown: overview.CategoryBreakdown


def monthly_by_category(session: Session, today: dt.date, months: int) -> list[MonthSpend]:
    """The last ``months`` calendar months (current one partial), oldest first."""
    first = month_start(add_months(today, -(months - 1)))
    out = []
    for i in range(months):
        start = add_months(first, i)
        end = min(add_months(start, 1) - dt.timedelta(days=1), today)
        out.append(
            MonthSpend(
                month=start.strftime("%Y-%m"),
                start=start,
                end=end,
                partial=end == today and start == month_start(today),
                breakdown=overview.spend_by_category(session, start, end, "primary"),
            )
        )
    return out


@dataclass(frozen=True)
class Recurring:
    merchant: str | None  # third-party text
    account_name: str
    account_mask: str | None
    avg_cents: int
    min_cents: int
    max_cents: int
    months_seen: int
    last_date: dt.date
    next_date: dt.date


def next_expected(last: dt.date, today: dt.date) -> dt.date:
    """A month after ``last``, rolled forward month by month until it isn't in the past."""
    nxt = add_months(last, 1)
    while nxt < today:
        nxt = add_months(nxt, 1)
    return nxt


def recurring_charges(session: Session, today: dt.date) -> list[Recurring]:
    """Monthly charges seen 3+ months that are still active, largest first."""
    rows = ledger.recurring(session, today - dt.timedelta(days=RECURRING_ACTIVE_DAYS))
    out = []
    for r in rows:
        last = dt.date.fromisoformat(str(r["last_date"]))
        out.append(
            Recurring(
                merchant=r["merchant_display"],
                account_name=r["account_name"],
                account_mask=r["account_mask"],
                avg_cents=r["avg_cents"],
                min_cents=r["min_cents"],
                max_cents=r["max_cents"],
                months_seen=r["distinct_months"],
                last_date=last,
                next_date=next_expected(last, today),
            )
        )
    return out


# --- subscription watch (Phase 5, chunk 36) -----------------------------------------
# Shared by recurring_charges (Claude), get_overview's notes and the dashboard's
# Spending → Recurring. v_recurring only keeps charges within 10% of their
# average, so a price change would make a subscription vanish from it; the
# watch looks at each merchant's monthly charges directly instead.

WATCH_LOOKBACK_DAYS = 400
MONTH_GAP = (25, 36)  # days between two monthly charges
STEADY_SHARE = 0.10  # earlier charges within 10% of each other
CHANGE_MIN_CENTS = 100  # a price change is at least $1 ...
CHANGE_MIN_SHARE = 0.03  # ... and 3%
NEW_WITHIN_DAYS = 75  # first charge this recent, with a second one a month later
STOPPED_AFTER_DAYS = RECURRING_ACTIVE_DAYS  # no charge for this long after a steady run
STOPPED_UNTIL_DAYS = 150  # older than this isn't news any more


@dataclass(frozen=True)
class Charge:
    date: dt.date
    amount_cents: int


@dataclass(frozen=True)
class SubscriptionChange:
    """A new, repriced or stopped monthly charge (``merchant`` is third-party text)."""

    kind: str  # new | price_up | price_down | stopped
    merchant: str | None
    account_name: str
    account_mask: str | None
    date: dt.date  # the charge that shows it (last charge, for stopped)
    amount_cents: int  # the latest amount
    previous_cents: int | None = None  # before a price change

    @property
    def change_cents(self) -> int | None:
        return None if self.previous_cents is None else self.amount_cents - self.previous_cents

    @property
    def summary(self) -> str:
        """Plain words with no third-party text (the caller adds the merchant)."""
        amt = f"${self.amount_cents / 100:,.2f}"
        if self.kind == "new":
            return f"new monthly charge of {amt} since {self.date.isoformat()}"
        if self.kind == "stopped":
            return f"monthly charge of {amt} stopped; last one {self.date.isoformat()}"
        prev = f"${(self.previous_cents or 0) / 100:,.2f}"
        word = "went up" if self.kind == "price_up" else "went down"
        return f"{word} from {prev} to {amt} on {self.date.isoformat()}"


def _monthly(charges: list[Charge]) -> bool:
    return all(MONTH_GAP[0] <= (b.date - a.date).days <= MONTH_GAP[1] for a, b in pairwise(charges))


def _steady(charges: list[Charge]) -> bool:
    amounts = [c.amount_cents for c in charges]
    avg = sum(amounts) / len(amounts)
    return all(abs(a - avg) <= avg * STEADY_SHARE for a in amounts)


def _watch_one(charges: list[Charge], today: dt.date) -> tuple[str, int | None] | None:
    """(kind, previous amount) for one merchant's charges, oldest first, or None."""
    last = charges[-1]
    since_last = (today - last.date).days
    # Stopped: a steady monthly run of 3+, then nothing for a while.
    if STOPPED_AFTER_DAYS < since_last <= STOPPED_UNTIL_DAYS:
        run = charges[-3:]
        if len(run) == 3 and _monthly(run) and _steady(run):
            return "stopped", None
        return None
    if since_last > STOPPED_AFTER_DAYS:
        return None
    # Price change: 2+ steady monthly charges, then a different amount a month later.
    if len(charges) >= 3:
        before, prev = charges[-3:-1], charges[-2]
        diff = last.amount_cents - prev.amount_cents
        if (
            _monthly(charges[-3:])
            and _steady(before)
            and abs(diff) >= max(CHANGE_MIN_CENTS, prev.amount_cents * CHANGE_MIN_SHARE)
        ):
            return ("price_up" if diff > 0 else "price_down"), prev.amount_cents
    # New: started recently and charged again a month later.
    first = charges[0]
    if (
        2 <= len(charges) <= 3
        and (today - first.date).days <= NEW_WITHIN_DAYS
        and _monthly(charges)
        and _steady(charges)
    ):
        return "new", None
    return None


def subscription_changes(session: Session, today: dt.date) -> list[SubscriptionChange]:
    """New, repriced and stopped monthly charges, newest first."""
    rows = _rows(
        session,
        """
        SELECT account_id, account_name, account_mask, date, amount_cents,
               COALESCE(merchant_name, raw_name) AS merchant,
               UPPER(TRIM(COALESCE(merchant_name, raw_name))) AS merchant_key
        FROM v_ledger
        WHERE kind = 'spend' AND pending = FALSE AND amount_cents > 0
          AND COALESCE(merchant_name, raw_name) IS NOT NULL
          AND date >= :since AND date <= :today
        ORDER BY date, id
        """,
        since=(today - dt.timedelta(days=WATCH_LOOKBACK_DAYS)).isoformat(),
        today=today.isoformat(),
    )
    groups: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        groups[(r["account_id"], r["merchant_key"])].append(r)
    out = []
    for group in groups.values():
        charges = [Charge(dt.date.fromisoformat(str(r["date"])), r["amount_cents"]) for r in group]
        months = [c.date.strftime("%Y-%m") for c in charges]
        if len(set(months)) != len(months):
            continue  # more than one charge in a month: not a subscription
        found = _watch_one(charges, today)
        if found is None:
            continue
        kind, previous = found
        last = group[-1]
        out.append(
            SubscriptionChange(
                kind=kind,
                merchant=last["merchant"],
                account_name=last["account_name"],
                account_mask=last["account_mask"],
                date=charges[0].date if kind == "new" else charges[-1].date,
                amount_cents=charges[-1].amount_cents,
                previous_cents=previous,
            )
        )
    out.sort(key=lambda c: (c.date, c.amount_cents), reverse=True)
    return out


WATCH_WORDS = {
    "new": ("new monthly charge", "new monthly charges"),
    "price_up": ("price increase", "price increases"),
    "price_down": ("price drop", "price drops"),
    "stopped": ("charge that stopped", "charges that stopped"),
}


def watch_note(changes: list[SubscriptionChange]) -> str | None:
    """One line for overviews (no third-party text), or None when nothing changed."""
    counts: dict[str, int] = defaultdict(int)
    for c in changes:
        counts[c.kind] += 1
    parts = [f"{n} {WATCH_WORDS[k][n != 1]}" for k in WATCH_WORDS if (n := counts.get(k, 0))]
    if not parts:
        return None
    return "Subscription watch: " + ", ".join(parts) + "."
