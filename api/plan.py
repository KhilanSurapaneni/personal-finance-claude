"""Plan screen: cash forecast and upcoming bills (Phase 5, chunks 30-31).

Every figure comes from ``db/queries/forecast.py`` and
``db/queries/obligations.py``, the same functions behind Claude's
``forecast_cash`` and ``upcoming_obligations``; nothing is computed here
beyond turning the results into JSON (integer cents, Plaid's sign: positive =
money out). Payees are third-party text: cleaned and truncated, shown as plain
text by the web app.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy.orm import Session

from common.text import clean
from db import schedule
from db.queries import forecast as fc
from db.queries import obligations as ob_q

MAX_DAYS = 120
DEFAULT_DAYS = 60
UPCOMING_DEFAULT_DAYS = 45
PAYEE_MAX = 80


def _payee(text: str | None) -> str | None:
    cleaned = clean(text)
    return cleaned[:PAYEE_MAX] if cleaned else None


def _event(e: fc.Event) -> dict[str, Any]:
    return {
        "date": e.date.isoformat(),
        "what": e.what,
        "amount_cents": e.amount_cents,
        "source": e.source,
        "account": None if e.account is None else str(e.account),
        "payee": _payee(e.payee),
        "note": e.note,
    }


def forecast_payload(
    session: Session,
    now: dt.datetime,
    days: int,
    *,
    purchase_cents: int | None = None,
    purchase_date: dt.date | None = None,
) -> dict[str, Any]:
    """The forecast as Claude's ``forecast_cash`` sees it, in cents."""
    f = fc.forecast(session, now, days, purchase_cents=purchase_cents, purchase_date=purchase_date)
    low_day, low = f.lowest
    check = f.purchase_check()
    return {
        "start": f.start.isoformat(),
        "end": f.end.isoformat(),
        "cash_now_cents": f.cash_now_cents,
        "cash_accounts": [
            {"account": str(ref), "cash_cents": c, "balance_date": d.isoformat()}
            for ref, c, d in f.cash_accounts
        ],
        "everyday_spending": {
            "per_day_cents": f.spending.per_day_cents,
            "based_on_days": f.spending.window_days,
        },
        "safety_floor": {"cents": f.floor_cents, "source": f.floor_source},
        "events": [_event(e) for e in f.events],
        "lowest": {"date": low_day.isoformat(), "cash_cents": low},
        "end_cash_cents": f.series[-1][1],
        "can_spend_today_cents": f.can_spend_today_cents,
        "daily_cash": [{"date": d.isoformat(), "cash_cents": c} for d, c in f.series],
        "not_counted": f.not_counted,
        "assumptions": fc.ASSUMPTIONS,
        "purchase": None
        if check is None
        else {
            "amount_cents": check.amount_cents,
            "date": check.date.isoformat(),
            "lowest": {"date": check.lowest_date.isoformat(), "cash_cents": check.lowest_cents},
            "stays_above_floor": check.stays_above_floor,
            "room_above_floor_cents": check.room_above_floor_cents,
            "most_that_day_cents": check.most_that_day_cents,
        },
    }


def _ask_claude_card_due(ref: ob_q.AccountRef) -> dict[str, str]:
    return {
        "claude": f"Tell Claude which day of the month your {ref} is paid.",
        "command": f"uv run python -m sync.cli obligations card-due {ref.id} <day>",
    }


def _occurrence(o: ob_q.Occurrence) -> dict[str, Any]:
    ob = o.obligation
    rule = schedule.parse(ob.rrule) if ob.rrule else None
    return {
        "obligation_id": ob.id,
        "date": o.date.isoformat(),
        "kind": ob.kind,
        "type": ob_q.KIND_LABEL[ob.kind],
        "label": ob.label,
        "payee": _payee(ob.merchant),
        "amount_cents": o.amount_cents,
        "amount_basis": ob_q.AMOUNT_BASIS[ob.amount_basis],
        "estimated": ob.amount_basis != "owner",
        "repeats": schedule.describe(rule, ob.last_seen) if rule else "once",
        "account": None if o.account is None else str(o.account),
        "paid_from": None if o.pay_from is None else str(o.pay_from),
        "late": o.late,
    }


def upcoming_payload(session: Session, today: dt.date, days: int) -> dict[str, Any]:
    """Claude's ``upcoming_obligations`` in cents, plus how to fix what's missing."""
    up = ob_q.upcoming(session, today, days)
    nxt = up.next_income
    return {
        "start": up.start.isoformat(),
        "end": up.end.isoformat(),
        "money_out_cents": up.out_cents,
        "money_in_cents": up.in_cents,
        "net_cents": up.net_cents,
        "next_income": None
        if nxt is None
        else {"date": nxt.date.isoformat(), "amount_cents": nxt.amount_cents},
        "money_out_before_next_income_cents": up.out_before_next_income_cents(),
        "items": [_occurrence(o) for o in up.occurrences],
        "cards_without_a_due_date": [
            {
                "account": str(ref),
                "account_id": ref.id,
                "owed_cents": owed,
                **_ask_claude_card_due(ref),
            }
            for ref, owed in up.unscheduled_cards
        ],
        "note": ob_q.UPCOMING_NOTE,
        "edit": {
            "claude": "Ask Claude to change an amount or day, add a bill or income, or stop "
            "counting one.",
            "command": "uv run python -m sync.cli obligations list",
        },
    }
