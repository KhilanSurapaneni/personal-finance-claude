"""get_holdings (CLAUDE.md §8.2): positions, value, cost basis, gain, allocation."""

from __future__ import annotations

from typing import Any

from db.queries import holdings
from mcp_server.tools._common import ToolEnv, ToolInputError, envelope, usd
from mcp_server.untrusted import untrusted

DEFAULT_LIMIT = 50
MAX_LIMIT = 500


def _position(p: holdings.Position, total: int) -> dict[str, Any]:
    row: dict[str, Any] = {
        "account": str(p.account),
        "ticker": holdings.display_ticker(p.ticker),
        "type": "cash" if p.is_cash else p.type,
        "quantity": round(p.quantity, 6),
        "value_usd": usd(p.value_cents),
        "pct_of_portfolio": holdings.pct(p.value_cents, total),
        "cost_basis_usd": None if p.is_cash else usd(p.cost_basis_cents),
        "gain_usd": usd(p.gain_cents),
        "gain_pct": p.gain_pct,
    }
    if p.price is not None:
        row["price_usd"] = p.price
    if p.name:
        row["untrusted_text"] = untrusted(name=p.name)
    return row


def get_holdings(
    env: ToolEnv, account_id: int | None = None, limit: int = DEFAULT_LIMIT
) -> dict[str, Any]:
    """Latest investment positions with totals, gain, allocation and 12-month activity."""
    if not 1 <= limit <= MAX_LIMIT:
        raise ToolInputError(f"limit must be between 1 and {MAX_LIMIT}")
    with env.session_factory() as s:
        pf = holdings.portfolio(s, env.today, account_id)
        if account_id is not None and not pf.accounts:
            raise ToolInputError("no holdings for that account_id (see get_accounts)")
        total = pf.value_cents
        a = pf.activity
        return envelope(
            s,
            env,
            {
                "total_value_usd": usd(total),
                "cost_basis_usd": usd(pf.cost_basis_cents),
                "unrealized_gain_usd": usd(pf.gain_cents),
                "unrealized_gain_pct": pf.gain_pct,
                "value_without_cost_basis_usd": usd(pf.basis_unknown_cents),
                "allocation": [
                    {"type": t, "value_usd": usd(c), "pct": holdings.pct(c, total)}
                    for t, c in pf.allocation.items()
                ],
                "accounts": [
                    {
                        "account": str(h.account),
                        "account_id": h.account.id,
                        "holdings_value_usd": usd(h.value_cents),
                        "reported_balance_usd": usd(h.balance_cents),
                        "holdings_date": h.date.isoformat(),
                    }
                    for h in pf.accounts
                ],
                "positions": [_position(p, total) for p in pf.positions[:limit]],
                "positions_total": len(pf.positions),
                "activity_last_12_months": {
                    "period": f"{a.start} to {a.end}",
                    "money_added_usd": usd(a.money_added_cents),
                    "money_withdrawn_usd": usd(a.money_withdrawn_cents),
                    "dividends_and_interest_usd": usd(a.dividends_interest_cents),
                    "bought_usd": usd(a.bought_cents),
                    "sold_usd": usd(a.sold_cents),
                    "fees_usd": usd(a.fees_cents),
                    "transactions": a.transactions,
                },
                "note": "Positions are from each account's latest holdings snapshot "
                "(holdings_date). Gain is unrealized and only where the institution "
                "reports cost basis; cash and money-market funds have none. Activity "
                "uses Plaid's investment transaction types and leaves out the core "
                "cash fund moving in and out. Security names are institution text.",
            },
        )
