"""Overview screen data (CLAUDE.md §13.4): balances, net worth trend, month to date.

Every figure comes from ``db.queries.overview``, the same functions behind
Claude's ``get_overview``, ``net_worth_history`` and ``spending_by_category``.
Money is integer cents: spend, income and credit owed are positive amounts.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import asdict
from typing import Any, Literal

from sqlalchemy.orm import Session

from common.config import add_months, month_start
from db.queries import overview, spending

Range = Literal["3m", "6m", "12m", "all"]
RANGE_MONTHS: dict[str, int | None] = {"3m": 3, "6m": 6, "12m": 12, "all": None}


def _point(p: overview.NetWorthPoint) -> dict[str, Any]:
    d = asdict(p)
    d["date"] = p.date.isoformat()
    return d


def overview_payload(session: Session, today: dt.date) -> dict[str, Any]:
    """Latest balances and this month's spending by Plaid category."""
    nw = overview.latest_net_worth(session)
    start = month_start(today)
    mtd = overview.period_totals(session, start, today)
    cats = overview.spend_by_category(session, start, today, "primary")
    return {
        "balances": None if nw is None else _point(nw),
        "month_to_date": {
            "start": start.isoformat(),
            "end": today.isoformat(),
            "spend_cents": mtd.spend_cents,
            "income_cents": mtd.income_cents,
            "net_cents": mtd.net_cents,
            "invested_cents": mtd.invested_cents,
            "possible_reimbursements_cents": mtd.reimbursement_cents,
            "pending_count": mtd.pending_count,
            "categories_total_cents": cats.total_cents,
            "categories": [asdict(c) for c in cats.categories],
        },
        "notes": [n]
        if (n := spending.watch_note(spending.subscription_changes(session, today)))
        else [],
    }


def net_worth_payload(session: Session, today: dt.date, range_: Range) -> dict[str, Any]:
    """Daily net worth points over the range (every snapshot date, oldest first)."""
    months = RANGE_MONTHS[range_]
    since = None if months is None else add_months(today, -months)
    points = overview.net_worth_daily(session, since)
    return {
        "range": range_,
        "since": None if since is None else since.isoformat(),
        "points": [_point(p) for p in points],
        "change_cents": overview.change_cents(points),
    }
