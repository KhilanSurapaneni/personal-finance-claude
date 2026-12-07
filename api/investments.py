"""Investments screen data (CLAUDE.md §13.4): value, gain, allocation, positions, activity.

Same figures as Claude's ``get_holdings`` (``db.queries.holdings``). Gain is
unrealized and only where the institution reports cost basis. Security names
are institution text, cleaned and shown as plain text. Money is integer cents.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import asdict
from typing import Any

from sqlalchemy.orm import Session

from common.text import clean
from db.queries import holdings, status
from db.queries.obligations import AccountRef


def _account(ref: AccountRef) -> str:
    return clean(str(ref)) or "Account"


def investments_payload(
    session: Session, today: dt.date, account_id: int | None = None
) -> dict[str, Any]:
    """The portfolio (all investment accounts, or one) as of each account's latest snapshot."""
    pf = holdings.portfolio(session, today, account_id)
    total = pf.value_cents
    ids = set(holdings.investment_account_ids(session, account_id))
    return {
        "total_value_cents": total,
        "cost_basis_cents": pf.cost_basis_cents,
        "gain_cents": pf.gain_cents,
        "gain_pct": pf.gain_pct,
        "value_without_cost_basis_cents": pf.basis_unknown_cents,
        "allocation": [
            {"type": t, "value_cents": c, "pct": holdings.pct(c, total)}
            for t, c in pf.allocation.items()
        ],
        "holdings_accounts": [
            {
                "account_id": h.account.id,
                "account": _account(h.account),
                "holdings_value_cents": h.value_cents,
                "reported_balance_cents": h.balance_cents,
                "holdings_date": h.date.isoformat(),
            }
            for h in pf.accounts
        ],
        # Every investment account with its reported balance, so the screen has
        # something true to show while Plaid sends no positions.
        "accounts": [
            {
                "account_id": r["id"],
                "item_id": r["item_id"],
                "account": clean(r["name"]) or "Account",
                "mask": r["mask"],
                "institution": r["institution"],
                "subtype": r["subtype"],
                "balance_cents": r["current_cents"],
                "balance_date": None if r["balance_date"] is None else str(r["balance_date"]),
            }
            for r in status.accounts(session)
            if r["id"] in ids
        ],
        "positions": [
            {
                "account_id": p.account.id,
                "account": _account(p.account),
                "ticker": holdings.display_ticker(p.ticker),
                "name": clean(p.name),
                "type": "cash" if p.is_cash else p.type,
                "quantity": round(p.quantity, 6),
                "value_cents": p.value_cents,
                "pct": holdings.pct(p.value_cents, total),
                "cost_basis_cents": None if p.is_cash else p.cost_basis_cents,
                "gain_cents": p.gain_cents,
                "gain_pct": p.gain_pct,
            }
            for p in pf.positions[:500]
        ],
        "positions_total": len(pf.positions),
        "activity": {
            **{k: v for k, v in asdict(pf.activity).items() if k not in ("start", "end")},
            "start": pf.activity.start.isoformat(),
            "end": pf.activity.end.isoformat(),
        },
    }
