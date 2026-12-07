"""upcoming_obligations (CLAUDE.md §6.4, §8.2): what's committed before money arrives."""

from __future__ import annotations

from typing import Any

from db import schedule
from db.queries import obligations
from mcp_server.tools._common import ToolEnv, ToolInputError, envelope, usd
from mcp_server.untrusted import untrusted

MAX_DAYS = 120
BASIS = obligations.AMOUNT_BASIS
KIND = obligations.KIND_LABEL


def _item(o: obligations.Occurrence) -> dict[str, Any]:
    ob = o.obligation
    rule = schedule.parse(ob.rrule) if ob.rrule else None
    row: dict[str, Any] = {
        "date": o.date.isoformat(),
        "type": KIND[ob.kind],
        "direction": "in" if o.is_income else "out",
        "amount_usd": usd(abs(o.amount_cents)),
        "account": str(o.account) if o.account else None,
        "amount_basis": BASIS[ob.amount_basis],
        "repeats": schedule.describe(rule, ob.last_seen) if rule else "once",
        "obligation_id": ob.id,
    }
    if ob.label:
        row["label"] = ob.label  # the owner's own name for it
    if ob.kind == "card_statement":
        row["paid_from"] = str(o.pay_from) if o.pay_from else "unknown"
    if o.late:
        row["late"] = True
    if ob.merchant:
        row["untrusted_text"] = untrusted(payee=ob.merchant)
    return row


def upcoming_obligations(env: ToolEnv, days: int = 45) -> dict[str, Any]:
    """Dated bills, card payments, rent and expected income for the next ``days``."""
    if not 1 <= days <= MAX_DAYS:
        raise ToolInputError(f"days must be between 1 and {MAX_DAYS}")
    with env.session_factory() as s:
        up = obligations.upcoming(s, env.today, days)
        nxt = up.next_income
        return envelope(
            s,
            env,
            {
                "start": up.start.isoformat(),
                "end": up.end.isoformat(),
                "money_out_usd": usd(up.out_cents),
                "money_in_usd": usd(up.in_cents),
                "net_usd": usd(up.net_cents),
                "next_income": (
                    {"date": nxt.date.isoformat(), "amount_usd": usd(-nxt.amount_cents)}
                    if nxt
                    else None
                ),
                "money_out_before_next_income_usd": usd(up.out_before_next_income_cents()),
                "items": [_item(o) for o in up.occurrences],
                "cards_without_a_due_date": [
                    {
                        "account": str(ref),
                        "account_id": ref.id,
                        "owed_usd": usd(owed),
                        "note": "Payment date unknown, so it isn't in the list or totals. "
                        "Ask the owner which day it's paid; when they tell you, call "
                        "set_card_due_day (or they can run `sync.cli obligations card-due`).",
                    }
                    for ref, owed in up.unscheduled_cards
                ],
                "note": obligations.UPCOMING_NOTE,
            },
        )
