"""get_overview, get_accounts, net_worth_history."""

from __future__ import annotations

from typing import Any

from common.config import month_start
from db.queries import overview, spending, status
from mcp_server.tools._common import ToolEnv, ToolInputError, add_months, envelope, usd

LIABILITY_TYPES = frozenset({"credit", "loan"})


def get_overview(env: ToolEnv) -> dict[str, Any]:
    """Net worth snapshot plus month-to-date spend (by bucket when categories are on)."""
    today = env.today
    with env.session_factory() as s:
        nw = overview.latest_net_worth(s)
        mtd = overview.period_totals(s, month_start(today), today)
        watch = spending.watch_note(spending.subscription_changes(s, today))
        notes = [f"{watch} Details: recurring_charges (changes)."] if watch else []
        return envelope(
            s,
            env,
            {
                "balances": None
                if nw is None
                else {
                    "date": str(nw.date),
                    "net_worth_usd": usd(nw.net_worth_cents),
                    "cash_usd": usd(nw.cash_cents),
                    "credit_owed_usd": usd(nw.owed_cents),
                    "invested_usd": usd(nw.invested_cents),
                    "accounts_counted": nw.accounts_counted,
                },
                "month_to_date": {
                    "start": mtd.start.isoformat(),
                    "end": mtd.end.isoformat(),
                    "net_spend_usd": usd(mtd.spend_cents),
                    "income_usd": usd(mtd.income_cents),
                    "net_cash_flow_usd": usd(mtd.net_cents),
                    "invested_usd": usd(mtd.invested_cents),
                    "possible_reimbursements_usd": usd(mtd.reimbursement_cents),
                    **(
                        {"spend_by_bucket_usd": {b: usd(c) for b, c in mtd.spend_by_bucket.items()}}
                        if env.categories
                        else {}
                    ),
                    "pending_transactions": mtd.pending_count,
                    "note": "Spend is net of merchant refunds but gross of possible "
                    "payment-app reimbursements; transfers between own accounts excluded.",
                },
                "notes": notes,
            },
        )


def get_accounts(env: ToolEnv) -> dict[str, Any]:
    """Every visible account with its latest balance."""
    with env.session_factory() as s:
        rows = status.accounts(s)
        accounts = [
            {
                "id": r["id"],
                "name": r["name"],
                "mask": r["mask"],
                "type": r["type"],
                "subtype": r["subtype"],
                "institution": r["institution"],
                "connection_status": r["item_status"],
                "balance_date": None if r["balance_date"] is None else str(r["balance_date"]),
                "current_usd": usd(r["current_cents"]),
                "available_usd": usd(r["available_cents"]),
                "limit_usd": usd(r["limit_cents"]),
                "balance_meaning": "amount owed" if r["type"] in LIABILITY_TYPES else "amount held",
            }
            for r in rows
        ]
        return envelope(s, env, {"accounts": accounts, "count": len(accounts)})


def net_worth_history(env: ToolEnv, months: int = 12) -> dict[str, Any]:
    """Month-end net worth series from daily balance snapshots."""
    if not 1 <= months <= 60:
        raise ToolInputError("months must be between 1 and 60")
    since = month_start(add_months(env.today, -(months - 1)))
    with env.session_factory() as s:
        points = status.net_worth_month_ends(s, since)
        series = [
            {
                "month": p["month"],
                "as_of_date": str(p["date"]),
                "net_worth_usd": usd(p["net_worth_cents"]),
                "cash_usd": usd(p["cash_cents"]),
                "credit_owed_usd": usd(p["owed_cents"]),
                "invested_usd": usd(p["invested_cents"]),
            }
            for p in points
        ]
        change = (
            usd(points[-1]["net_worth_cents"] - points[0]["net_worth_cents"])
            if len(points) >= 2
            else None
        )
        return envelope(
            s,
            env,
            {
                "series": series,
                "change_usd": change,
                "note": "History starts when balance snapshots began; months without a "
                "snapshot are omitted.",
            },
        )
