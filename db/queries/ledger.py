"""Transaction, cash-flow and recurring-charge queries over the ledger views.

Every filter is a bound parameter; no caller-supplied text is ever formatted
into SQL. Amounts are integer cents with Plaid's sign (positive = money out).
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from db.queries.status import _rows

HARD_LIMIT = 500
UNKNOWN_CATEGORY = "UNKNOWN"
# What counts as spending everywhere: purchases net of merchant refunds; possible
# Venmo/PayPal reimbursements are reported separately (§6.2).
SPEND_CONDITION = "kind IN ('spend', 'refund') AND NOT is_possible_reimbursement"


def _like(term: str) -> str:
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


@dataclass(frozen=True)
class TxnFilter:
    """Filters for ``search``. Dates are inclusive; amount bounds are magnitudes."""

    start: dt.date
    end: dt.date
    query: str | None = None
    bucket: str | None = None
    plaid_category: str | None = None
    account_id: int | None = None
    min_cents: int | None = None
    max_cents: int | None = None
    include_transfers: bool = False
    # Only rows counted as spending (purchases and merchant refunds, not possible
    # P2P reimbursements), so a list sums to the category totals.
    spend_only: bool = False

    def where(self) -> tuple[str, dict[str, Any]]:
        clauses = ["date >= :start", "date <= :end"]
        params: dict[str, Any] = {"start": self.start.isoformat(), "end": self.end.isoformat()}
        if self.query:
            clauses.append(
                "(COALESCE(merchant_name, '') LIKE :q ESCAPE '\\'"
                " OR COALESCE(raw_name, '') LIKE :q ESCAPE '\\')"
            )
            params["q"] = _like(self.query)
        if self.bucket:
            clauses.append("bucket = :bucket")
            params["bucket"] = self.bucket
        if self.plaid_category and self.plaid_category.upper() == UNKNOWN_CATEGORY:
            # Same grouping as spend_by_plaid_category: no label counts as UNKNOWN.
            clauses.append("COALESCE(plaid_pfc_primary, :pfc) = :pfc")
            params["pfc"] = UNKNOWN_CATEGORY
        elif self.plaid_category:
            clauses.append("(plaid_pfc_primary = :pfc OR plaid_pfc_detailed = :pfc)")
            params["pfc"] = self.plaid_category.upper()
        if self.spend_only:
            clauses.append(SPEND_CONDITION)
        if self.account_id is not None:
            clauses.append("account_id = :account_id")
            params["account_id"] = self.account_id
        if self.min_cents is not None:
            clauses.append("ABS(amount_cents) >= :min_cents")
            params["min_cents"] = self.min_cents
        if self.max_cents is not None:
            clauses.append("ABS(amount_cents) <= :max_cents")
            params["max_cents"] = self.max_cents
        return " AND ".join(clauses), params

    @property
    def view(self) -> str:
        return "v_ledger_all" if self.include_transfers else "v_ledger"


def search(
    session: Session, f: TxnFilter, limit: int
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Matching rows (newest first, at most ``limit``) and totals over **all** matches."""
    where, params = f.where()
    limit = max(1, min(limit, HARD_LIMIT))
    rows = _rows(
        session,
        f"""
        SELECT id, date, amount_cents, merchant_name, raw_name, account_id, account_name,
               account_mask, institution_name, bucket, kind, pending,
               plaid_pfc_primary, plaid_pfc_detailed,
               transfer_rule, transfer_confirmed, is_possible_reimbursement
        FROM {f.view} WHERE {where}
        ORDER BY date DESC, id DESC
        LIMIT :limit
        """,  # noqa: S608 - view name is one of two constants; values are bound
        **params,
        limit=limit,
    )
    totals = _rows(
        session,
        f"""
        SELECT COUNT(*) AS count,
               COALESCE(SUM(CASE WHEN amount_cents > 0 THEN amount_cents ELSE 0 END), 0)
                   AS out_cents,
               COALESCE(SUM(CASE WHEN amount_cents < 0 THEN -amount_cents ELSE 0 END), 0)
                   AS in_cents,
               COALESCE(SUM(CASE WHEN kind IN ('spend', 'refund')
                                  AND NOT is_possible_reimbursement
                                 THEN amount_cents ELSE 0 END), 0) AS net_spend_cents,
               COALESCE(SUM(CASE WHEN is_possible_reimbursement THEN -amount_cents ELSE 0 END), 0)
                   AS reimbursement_cents,
               COALESCE(SUM(CASE WHEN pending THEN 1 ELSE 0 END), 0) AS pending_count,
               COALESCE(SUM(CASE WHEN transfer_confirmed = FALSE THEN 1 ELSE 0 END), 0)
                   AS unconfirmed_transfer_count
        FROM {f.view} WHERE {where}
        """,  # noqa: S608 - as above
        **params,
    )[0]
    return rows, totals


def period_by_bucket(session: Session, start: dt.date, end: dt.date) -> list[dict[str, Any]]:
    """Spend (net of refunds), income and investment contributions per bucket in a window."""
    return _rows(
        session,
        """
        SELECT bucket,
               SUM(CASE WHEN kind IN ('spend', 'refund') AND NOT is_possible_reimbursement
                        THEN amount_cents ELSE 0 END) AS spend_cents,
               SUM(CASE WHEN is_possible_reimbursement THEN -amount_cents ELSE 0 END)
                   AS reimbursement_cents,
               SUM(CASE WHEN kind = 'income' THEN -amount_cents ELSE 0 END) AS income_cents,
               SUM(CASE WHEN kind = 'investment'
                         AND account_type NOT IN ('investment', 'brokerage')
                        THEN amount_cents ELSE 0 END) AS invested_cents,  -- cash side only
               SUM(CASE WHEN pending THEN 1 ELSE 0 END) AS pending_count
        FROM v_ledger
        WHERE date >= :start AND date <= :end
        GROUP BY bucket
        ORDER BY bucket
        """,
        start=start.isoformat(),
        end=end.isoformat(),
    )


def monthly_cash_flow(session: Session, first_month: str) -> list[dict[str, Any]]:
    """Rows of ``v_monthly_cash_flow`` from ``first_month`` (``YYYY-MM``) on."""
    return _rows(
        session,
        "SELECT * FROM v_monthly_cash_flow WHERE month >= :m ORDER BY month, bucket",
        m=first_month,
    )


def recurring(session: Session, active_since: dt.date) -> list[dict[str, Any]]:
    """Recurring candidates whose last charge is on/after ``active_since``."""
    return _rows(
        session,
        """
        SELECT * FROM v_recurring
        WHERE last_date >= :since
        ORDER BY avg_cents DESC
        """,
        since=active_since.isoformat(),
    )


def spend_by_plaid_category(
    session: Session, start: dt.date, end: dt.date, level: str
) -> list[dict[str, Any]]:
    """Net spend per Plaid category (``level`` = primary | detailed) in a window.

    For studying spending before choosing the app's own categories. Same spend
    definition as everywhere else: merchant refunds net in, transfers and
    possible P2P reimbursements don't.
    """
    column = {"primary": "plaid_pfc_primary", "detailed": "plaid_pfc_detailed"}[level]
    return _rows(
        session,
        f"""
        SELECT COALESCE({column}, '{UNKNOWN_CATEGORY}') AS category,
               SUM(amount_cents) AS spend_cents,
               COUNT(*) AS txn_count,
               SUM(CASE WHEN amount_cents < 0 THEN 1 ELSE 0 END) AS refund_count
        FROM v_ledger
        WHERE date >= :start AND date <= :end
          AND {SPEND_CONDITION}
        GROUP BY COALESCE({column}, '{UNKNOWN_CATEGORY}')
        ORDER BY spend_cents DESC
        """,  # noqa: S608 - column is one of two constants; values are bound
        start=start.isoformat(),
        end=end.isoformat(),
    )
