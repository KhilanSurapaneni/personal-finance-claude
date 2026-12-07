"""Overview figures shared by Claude's tools and the dashboard (CLAUDE.md §8.2, §13.1).

``get_overview``, ``net_worth_history`` and ``spending_by_category`` (MCP) and
the dashboard's Overview screen all call these, so the two can't disagree.
Everything is integer cents with the ledger's sign conventions: spend and
income are positive amounts; ``owed_cents`` is a positive amount owed.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from db.queries import ledger, status


@dataclass(frozen=True)
class MonthToDate:
    """Spend (net of refunds), income and contributions over ``start``..``end``."""

    start: dt.date
    end: dt.date
    spend_cents: int
    income_cents: int
    invested_cents: int  # contributions from cash accounts to investments
    reimbursement_cents: int  # possible Venmo/PayPal paybacks (not netted)
    pending_count: int
    spend_by_bucket: dict[str, int] = field(default_factory=dict)

    @property
    def net_cents(self) -> int:
        """Income minus spend (positive = more came in than went out)."""
        return self.income_cents - self.spend_cents


def period_totals(session: Session, start: dt.date, end: dt.date) -> MonthToDate:
    """Totals over a window, plus spend per bucket (non-zero buckets only)."""
    rows = ledger.period_by_bucket(session, start, end)
    return MonthToDate(
        start=start,
        end=end,
        spend_cents=sum(r["spend_cents"] for r in rows),
        income_cents=sum(r["income_cents"] for r in rows),
        invested_cents=sum(r["invested_cents"] for r in rows),
        reimbursement_cents=sum(r["reimbursement_cents"] for r in rows),
        pending_count=sum(r["pending_count"] for r in rows),
        spend_by_bucket={r["bucket"]: r["spend_cents"] for r in rows if r["spend_cents"]},
    )


@dataclass(frozen=True)
class CategorySpend:
    category: str  # Plaid's label, e.g. FOOD_AND_DRINK (or UNKNOWN)
    spend_cents: int  # net of refunds; can be negative if refunds exceed spend
    share_pct: float | None  # of the window's total net spend
    transactions: int
    refunds: int


@dataclass(frozen=True)
class CategoryBreakdown:
    start: dt.date
    end: dt.date
    level: str
    total_cents: int
    categories: list[CategorySpend]  # largest first


def spend_by_category(
    session: Session, start: dt.date, end: dt.date, level: str = "primary"
) -> CategoryBreakdown:
    """Net spend per Plaid category (``primary`` or ``detailed``) with shares."""
    rows = ledger.spend_by_plaid_category(session, start, end, level)
    total = sum(r["spend_cents"] for r in rows)
    return CategoryBreakdown(
        start=start,
        end=end,
        level=level,
        total_cents=total,
        categories=[
            CategorySpend(
                category=r["category"],
                spend_cents=r["spend_cents"],
                share_pct=round(100 * r["spend_cents"] / total, 1) if total else None,
                transactions=r["txn_count"],
                refunds=r["refund_count"],
            )
            for r in rows
        ],
    )


@dataclass(frozen=True)
class NetWorthPoint:
    date: dt.date
    net_worth_cents: int
    cash_cents: int
    owed_cents: int
    invested_cents: int
    accounts_counted: int

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> NetWorthPoint:
        return cls(
            date=dt.date.fromisoformat(str(row["date"])),
            net_worth_cents=row["net_worth_cents"],
            cash_cents=row["cash_cents"],
            owed_cents=row["owed_cents"],
            invested_cents=row["invested_cents"],
            accounts_counted=row["account_count"],
        )


def latest_net_worth(session: Session) -> NetWorthPoint | None:
    """Net worth, cash, credit owed and invested on the newest snapshot date."""
    row = status.latest_net_worth(session)
    return None if row is None else NetWorthPoint.from_row(row)


def net_worth_daily(session: Session, since: dt.date | None = None) -> list[NetWorthPoint]:
    """Every snapshot date from ``since`` on (all history when None), oldest first."""
    rows = status.net_worth_rows(session, since or dt.date.min)
    return [NetWorthPoint.from_row(r) for r in rows]


def change_cents(points: list[NetWorthPoint]) -> int | None:
    """Net worth change from the first point to the last (None with fewer than two)."""
    return points[-1].net_worth_cents - points[0].net_worth_cents if len(points) >= 2 else None
