"""Spending screen data (CLAUDE.md §13.4): months by Plaid category, transactions, recurring.

Same definitions as Claude's tools (``db.queries``): transfers between own
accounts are excluded, merchant refunds net against spend, and possible
Venmo/PayPal reimbursements are labeled rather than subtracted. Third-party
text (merchants, descriptions) is cleaned and truncated here and shown by the
PWA as plain text only. Money is integer cents with Plaid's sign
(positive = out).
"""

from __future__ import annotations

import datetime as dt
from dataclasses import asdict
from typing import Any

from sqlalchemy.orm import Session

from common.text import clean
from db.queries import ledger, spending

MAX_QUERY_LEN = 100
DEFAULT_LIMIT = 50


def _account(name: str | None, mask: str | None) -> str:
    """Account label like ``Rewards Card …4242`` (no suffix when there is no mask)."""
    label = clean(name) or "Account"
    return f"{label} …{mask}" if mask else label


def months_payload(session: Session, today: dt.date, months: int) -> dict[str, Any]:
    """Spend per category for each of the last ``months`` months (oldest first)."""
    return {
        "months": [
            {
                "month": m.month,
                "start": m.start.isoformat(),
                "end": m.end.isoformat(),
                "partial": m.partial,
                "total_cents": m.breakdown.total_cents,
                "categories": [asdict(c) for c in m.breakdown.categories],
            }
            for m in spending.monthly_by_category(session, today, months)
        ]
    }


def transactions_payload(session: Session, f: ledger.TxnFilter, limit: int) -> dict[str, Any]:
    """Matching transactions (newest first, at most ``limit``) and totals over all matches."""
    rows, totals = ledger.search(session, f, limit)
    return {
        "totals": {
            "matches": totals["count"],
            "returned": len(rows),
            "out_cents": totals["out_cents"],
            "in_cents": totals["in_cents"],
            "net_spend_cents": totals["net_spend_cents"],
            "possible_reimbursements_cents": totals["reimbursement_cents"],
            "pending": totals["pending_count"],
        },
        "transactions": [
            {
                "id": r["id"],
                "date": str(r["date"]),
                "amount_cents": r["amount_cents"],
                "kind": r["kind"],
                "category": r["plaid_pfc_primary"] or ledger.UNKNOWN_CATEGORY,
                "account_id": r["account_id"],
                "account": _account(r["account_name"], r["account_mask"]),
                "institution": r["institution_name"],
                "pending": bool(r["pending"]),
                "possible_reimbursement": bool(r["is_possible_reimbursement"]),
                "merchant": clean(r["merchant_name"]),
                "description": clean(r["raw_name"]),
            }
            for r in rows
        ],
    }


def recurring_payload(session: Session, today: dt.date) -> dict[str, Any]:
    """Active monthly charges with next expected dates (matches ``recurring_charges``)."""
    found = spending.recurring_charges(session, today)
    monthly = sum(r.avg_cents for r in found)
    return {
        "charges": [
            {
                "merchant": clean(r.merchant),
                "account": _account(r.account_name, r.account_mask),
                "amount_cents": r.avg_cents,
                "min_cents": r.min_cents,
                "max_cents": r.max_cents,
                "months_seen": r.months_seen,
                "last_date": r.last_date.isoformat(),
                "next_date": r.next_date.isoformat(),
            }
            for r in found
        ],
        "monthly_total_cents": monthly,
        "annualized_cents": monthly * 12,
        "changes": [
            {
                "change": c.kind,
                "merchant": clean(c.merchant),
                "account": _account(c.account_name, c.account_mask),
                "date": c.date.isoformat(),
                "amount_cents": c.amount_cents,
                "previous_cents": c.previous_cents,
                "change_cents": c.change_cents,
            }
            for c in spending.subscription_changes(session, today)
        ],
    }
