"""forecast_cash (CLAUDE.md §8.2): day-by-day cash and "can I afford X"."""

from __future__ import annotations

import datetime as dt
from typing import Any

from db.queries import forecast as fc
from mcp_server.tools._common import (
    ToolEnv,
    ToolInputError,
    envelope,
    parse_date,
    to_cents,
    usd,
)
from mcp_server.untrusted import untrusted

MAX_DAYS = 120
ASSUMPTIONS = fc.ASSUMPTIONS


def _event(e: fc.Event) -> dict[str, Any]:
    row: dict[str, Any] = {
        "date": e.date.isoformat(),
        "what": e.what,
        "direction": "in" if e.amount_cents < 0 else "out",
        "amount_usd": usd(abs(e.amount_cents)),
        "source": e.source,
    }
    if e.account:
        row["account"] = str(e.account)
    if e.note:
        row["note"] = e.note
    if e.payee:
        row["untrusted_text"] = untrusted(payee=e.payee)
    return row


def forecast_cash(
    env: ToolEnv,
    days: int = 60,
    planned_purchase_usd: float | None = None,
    purchase_date: str | None = None,
    safety_floor_usd: float | None = None,
) -> dict[str, Any]:
    """Project cash day by day; optionally test a planned purchase against the floor."""
    if not 1 <= days <= MAX_DAYS:
        raise ToolInputError(f"days must be between 1 and {MAX_DAYS}")
    purchase = to_cents(planned_purchase_usd, "planned_purchase_usd")
    if purchase == 0:
        raise ToolInputError("planned_purchase_usd must be more than 0")
    floor = to_cents(safety_floor_usd, "safety_floor_usd")
    today = env.today
    on = parse_date(purchase_date, "purchase_date") if purchase_date else None
    if on is not None and purchase is None:
        raise ToolInputError("purchase_date needs planned_purchase_usd")
    if on is not None and not today <= on <= today + dt.timedelta(days=days):
        raise ToolInputError(f"purchase_date must be between today and {days} days from now")

    with env.session_factory() as s:
        f = fc.forecast(
            s, env.now(), days, purchase_cents=purchase, purchase_date=on, floor_cents=floor
        )
        low_day, low = f.lowest
        payload: dict[str, Any] = {
            "start": f.start.isoformat(),
            "end": f.end.isoformat(),
            "cash_now_usd": usd(f.cash_now_cents),
            "cash_accounts": [
                {"account": str(ref), "cash_usd": usd(c), "balance_date": d.isoformat()}
                for ref, c, d in f.cash_accounts
            ],
            "everyday_spending": {
                "per_day_usd": usd(f.spending.per_day_cents),
                "based_on_days": f.spending.window_days,
                "period": (f"{f.spending.start} to {f.spending.end}" if f.spending.start else None),
            },
            "safety_floor": {"usd": usd(f.floor_cents), "source": f.floor_source},
            "events": [_event(e) for e in f.events],
            "lowest": {"date": low_day.isoformat(), "cash_usd": usd(low)},
            "end_cash_usd": usd(f.series[-1][1]),
            "can_spend_today_usd": usd(f.can_spend_today_cents),
            "daily_cash": [{"date": d.isoformat(), "cash_usd": usd(c)} for d, c in f.series],
            "not_counted": f.not_counted,
            "assumptions": ASSUMPTIONS,
        }
        check = f.purchase_check()
        if check is not None:
            payload["purchase"] = {
                "amount_usd": usd(check.amount_cents),
                "date": check.date.isoformat(),
                "lowest_with_purchase": {
                    "date": check.lowest_date.isoformat(),
                    "cash_usd": usd(check.lowest_cents),
                },
                "stays_above_floor": check.stays_above_floor,
                "room_above_floor_usd": usd(check.room_above_floor_cents),
                "most_you_could_spend_that_day_usd": usd(check.most_that_day_cents),
            }
        return envelope(s, env, payload)
