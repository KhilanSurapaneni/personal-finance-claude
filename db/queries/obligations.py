"""Upcoming obligations: dated outflows and expected income (CLAUDE.md §6.4).

Shared by the MCP tool (read-only), the CLI, and (next) the cash forecast.
The ``obligations`` rows are maintained by ``sync.obligations`` and the owner.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from db import schedule
from db.models import Account, BalanceSnapshot, Institution, Item, Obligation

LATE_GRACE_DAYS = 5  # expected in the last few days but not in the data yet
MONTHLY_MIN_GAP_DAYS = 14
MEMO = re.compile(r'\s*".*"\s*$')  # Venmo/PayPal descriptions end with "the memo"


# Wording shared by Claude's upcoming_obligations and the dashboard's Plan tab.
AMOUNT_BASIS = {
    "owner": "set by the owner",
    "current_balance": "full balance owed now (estimate; the statement may be lower)",
    "highest_recent": "highest of the last 3 payments (estimate)",
    "lowest_recent": "lowest of the last 3 deposits (estimate)",
}
KIND_LABEL = {
    "card_statement": "card payment",
    "rent": "rent",
    "tuition": "tuition",
    "bill": "bill",
    "income": "income",
}
UPCOMING_NOTE = (
    "Detected from repeating transactions or entered by the owner. "
    "Amounts lean conservative (bills high, income low, cards at the full "
    "balance). Only the next payment of each card is listed; later ones "
    "depend on future spending. Subscriptions charged to a card are inside "
    "that card's payment. `late` = expected in the last few days but not "
    "in the data yet."
)


def payee_key(merchant_name: str | None, raw_name: str | None) -> str | None:
    """Group key for a payee/payer: name without the P2P memo, case-folded.

    Detected obligations are keyed by it (``out:<account>:<key>``), so the
    forecast can tell which past payments are already listed as obligations.
    """
    name = MEMO.sub("", (merchant_name or raw_name or "")).strip()
    return " ".join(name.upper().split()) or None


@dataclass(frozen=True)
class AccountRef:
    id: int
    name: str
    mask: str | None
    institution: str
    owner_named: bool = False  # the owner's display name already says what it is

    def __str__(self) -> str:
        name = self.name
        if not self.owner_named and self.institution.lower() not in name.lower():
            name = f"{self.institution} {name}"
        return f"{name} (••{self.mask})" if self.mask else name


@dataclass(frozen=True)
class Occurrence:
    """One dated payment or deposit."""

    obligation: Obligation
    date: dt.date
    amount_cents: int  # + out, - in
    late: bool  # expected before today, not seen in the data yet
    account: AccountRef | None
    pay_from: AccountRef | None

    @property
    def is_income(self) -> bool:
        return self.amount_cents < 0


@dataclass
class Upcoming:
    """Everything due in a window, plus what couldn't be placed on a date."""

    start: dt.date
    end: dt.date
    occurrences: list[Occurrence] = field(default_factory=list)
    unscheduled_cards: list[tuple[AccountRef, int]] = field(default_factory=list)

    @property
    def out_cents(self) -> int:
        return sum(o.amount_cents for o in self.occurrences if not o.is_income)

    @property
    def in_cents(self) -> int:
        return -sum(o.amount_cents for o in self.occurrences if o.is_income)

    @property
    def net_cents(self) -> int:
        """Expected income minus committed outflows (positive = more coming in)."""
        return self.in_cents - self.out_cents

    @property
    def next_income(self) -> Occurrence | None:
        return next((o for o in self.occurrences if o.is_income), None)

    def out_before_next_income_cents(self) -> int:
        """Committed outflows due on or before the next expected income."""
        nxt = self.next_income
        return sum(
            o.amount_cents
            for o in self.occurrences
            if not o.is_income and (nxt is None or o.date <= nxt.date)
        )


def account_refs(session: Session) -> dict[int, AccountRef]:
    rows = session.execute(
        select(Account, Institution.name)
        .join(Item, Item.id == Account.item_id)
        .join(Institution, Institution.id == Item.institution_id)
    ).all()
    return {
        a.id: AccountRef(a.id, a.display_name or a.name, a.mask, inst, a.display_name is not None)
        for a, inst in rows
    }


def first_occurrences(
    ob: Obligation, start: dt.date, end: dt.date, today: dt.date
) -> list[tuple[dt.date, bool]]:
    """(date, late) pairs for one obligation in [start, end]."""
    late_from = today - dt.timedelta(days=LATE_GRACE_DAYS)
    if ob.rrule is None:
        days = [ob.due_date] if ob.due_date else []
    else:
        rule = schedule.parse(ob.rrule)
        if ob.last_seen is not None:
            # Detected: the next one after the last time it happened. A monthly one
            # paid a little early or late (pay on Fri the 14th for Sun the 15th)
            # mustn't produce a second one days later, so skip half a cycle.
            anchor = ob.last_seen
            if rule.freq == "MONTHLY":
                anchor += dt.timedelta(days=MONTHLY_MIN_GAP_DAYS * rule.interval)
        elif ob.due_date is not None:
            # Manual: due_date is the first one. Weekly steps from the anchor, so
            # start one step earlier; monthly takes the next month-day after it.
            step = dt.timedelta(weeks=rule.interval) if rule.freq == "WEEKLY" else dt.timedelta(1)
            anchor = ob.due_date - step
        else:
            anchor = today - dt.timedelta(days=1)
        days = schedule.occurrences(rule, anchor, late_from, end)
    out = [(d, d < today) for d in days if d is not None and late_from <= d <= end]
    if ob.kind == "card_statement":
        out = out[:1]  # later statements depend on spending that hasn't happened
    return [(d, late) for d, late in out if d >= start or late]


def upcoming(session: Session, today: dt.date, days: int) -> Upcoming:
    """Active obligations due from today through ``today + days`` (plus late ones)."""
    end = today + dt.timedelta(days=days)
    refs = account_refs(session)
    result = Upcoming(start=today, end=end)
    rows = session.scalars(select(Obligation).where(Obligation.status == "active")).all()
    for ob in rows:
        if ob.amount_cents == 0:
            continue
        for day, late in first_occurrences(ob, today, end, today):
            result.occurrences.append(
                Occurrence(
                    obligation=ob,
                    date=day,
                    amount_cents=ob.amount_cents,
                    late=late,
                    account=refs.get(ob.account_id) if ob.account_id else None,
                    pay_from=refs.get(ob.pay_from_account_id) if ob.pay_from_account_id else None,
                )
            )
    result.occurrences.sort(key=lambda o: (o.date, o.amount_cents < 0, o.obligation.id))

    # Cards with any schedule (an owner-turned-off one included) aren't "unknown".
    scheduled = set(
        session.scalars(
            select(Obligation.account_id).where(
                Obligation.kind == "card_statement", Obligation.status != "stopped"
            )
        )
    )
    latest = aliased(BalanceSnapshot)
    cards = session.execute(
        select(Account.id, BalanceSnapshot.current_cents)
        .join(Item, Item.id == Account.item_id)
        .join(BalanceSnapshot, BalanceSnapshot.account_id == Account.id)
        .where(
            Item.status != "revoked",
            Account.type == "credit",
            Account.is_hidden.is_(False),
            BalanceSnapshot.date
            == select(latest.date)
            .where(latest.account_id == Account.id)
            .order_by(latest.date.desc())
            .limit(1)
            .scalar_subquery(),
        )
    ).all()
    for account_id, owed in cards:
        if account_id not in scheduled and (owed or 0) > 0:
            result.unscheduled_cards.append((refs[account_id], owed or 0))
    return result
