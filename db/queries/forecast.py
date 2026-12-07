"""Cash forecast (CLAUDE.md §6.4, §8.2 ``forecast_cash``): can I afford X?

    cash(day) = cash now
              - everyday spending per day x days elapsed
              + income and - bills/rent/card payments due by that day
              - planned expenses (approved profile facts) and the purchase asked about

"Cash" is every bank-type account (checking, savings, Venmo, PayPal): money
that can pay for things. A purchase is affordable if the lowest point of the
projection stays at or above the owner's safety floor.

Everything leans cautious, because a wrong "yes" costs more than a wrong "no":

- Everyday spending is the average daily spend over the last 90 days (all
  accounts, cards included, net of refunds, without the bills and rent that
  are already listed as obligations), counted as leaving cash the same day
  even when it goes on a card. One-off purchases in that window push it up.
- Income that was expected but hasn't arrived isn't counted; a payment that
  was expected but hasn't gone out still is, today.
- A card whose payment date is unknown is counted as due today.
- Obligations use their conservative amounts (``sync.obligations``).

Only owner-approved profile facts are used (never pending ones): the safety
floor from ``preferences/safety_floor`` and dated ``planned_expenses``, taking
the first dollar amount written in the fact.
"""

from __future__ import annotations

import datetime as dt
import math
import re
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from db import profile
from db.models import Account, BalanceSnapshot, Item, Obligation, ProfileFact, Transaction
from db.queries.obligations import AccountRef, Occurrence, account_refs, payee_key, upcoming
from db.queries.status import _rows

SPEND_WINDOW_DAYS = 90
MIN_SPEND_HISTORY_DAYS = 30
FLOOR_SUBJECT = "safety_floor"
_DOLLARS = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d+)(\.\d{1,2})?")
_PAYEE_KEY = re.compile(r"^out:(\d+):(.+)$")


ASSUMPTIONS = [
    "Cash = every bank-type account (checking, savings, P2P payment apps), latest balance.",
    "Everyday spending = average per day over the last 90 days (cards included, net of "
    "refunds, without the bills and rent listed as events), counted as leaving cash the "
    "same day. One-off purchases in that period push it up.",
    "Income that was expected but hasn't arrived isn't counted. A card with no known due "
    "date is counted as paid today. Obligation amounts are cautious estimates.",
    "Investment contributions and transfers between your own accounts aren't included.",
]


def dollars_in(text: str) -> int | None:
    """First dollar amount written in ``text``, in cents ("$1,200" → 120000)."""
    m = _DOLLARS.search(text)
    if m is None:
        return None
    return int(Decimal(m.group(1).replace(",", "") + (m.group(2) or "")) * 100)


@dataclass(frozen=True)
class Event:
    """Something that moves cash on a day (+ out, - in, like the ledger)."""

    date: dt.date
    amount_cents: int
    what: str
    source: str
    account: AccountRef | None = None
    payee: str | None = None  # third-party text
    note: str | None = None


@dataclass(frozen=True)
class Spending:
    per_day_cents: int
    window_days: int
    total_cents: int
    start: dt.date | None
    end: dt.date | None


@dataclass
class Forecast:
    start: dt.date
    end: dt.date
    cash_accounts: list[tuple[AccountRef, int, dt.date]]
    spending: Spending
    floor_cents: int
    floor_source: str
    events: list[Event]
    series: list[tuple[dt.date, int]]  # without the purchase
    not_counted: list[str] = field(default_factory=list)
    purchase: Event | None = None

    @property
    def cash_now_cents(self) -> int:
        return sum(c for _, c, _ in self.cash_accounts)

    @property
    def lowest(self) -> tuple[dt.date, int]:
        return min(self.series, key=lambda p: (p[1], p[0]))

    def lowest_with_purchase(self) -> tuple[dt.date, int]:
        if self.purchase is None:
            return self.lowest
        p = self.purchase
        adjusted = [(d, c - (p.amount_cents if d >= p.date else 0)) for d, c in self.series]
        return min(adjusted, key=lambda x: (x[1], x[0]))

    def spendable_on(self, day: dt.date) -> int:
        """Most that could go out on ``day`` while every later day stays at the floor."""
        return min(c for d, c in self.series if d >= day) - self.floor_cents

    @property
    def can_spend_today_cents(self) -> int:
        """Most that could go out today and stay above the floor (never below 0)."""
        return max(self.spendable_on(self.start), 0)

    def purchase_check(self) -> PurchaseCheck | None:
        """Whether the planned purchase keeps cash above the floor, or None without one."""
        if self.purchase is None:
            return None
        low_day, low = self.lowest_with_purchase()
        return PurchaseCheck(
            amount_cents=self.purchase.amount_cents,
            date=self.purchase.date,
            lowest_date=low_day,
            lowest_cents=low,
            stays_above_floor=low >= self.floor_cents,
            room_above_floor_cents=low - self.floor_cents,
            most_that_day_cents=max(self.spendable_on(self.purchase.date), 0),
        )


@dataclass(frozen=True)
class PurchaseCheck:
    """A planned purchase tested against the forecast (shared by Claude and the dashboard)."""

    amount_cents: int
    date: dt.date
    lowest_date: dt.date
    lowest_cents: int
    stays_above_floor: bool
    room_above_floor_cents: int
    most_that_day_cents: int


def cash_accounts(session: Session) -> list[tuple[AccountRef, int, dt.date]]:
    """Latest balance of every bank-type account (available if reported, else current)."""
    refs = account_refs(session)
    latest = aliased(BalanceSnapshot)
    rows = session.execute(
        select(Account.id, BalanceSnapshot)
        .join(Item, Item.id == Account.item_id)
        .join(BalanceSnapshot, BalanceSnapshot.account_id == Account.id)
        .where(
            Item.status != "revoked",
            Account.type == "depository",
            Account.is_hidden.is_(False),
            BalanceSnapshot.date
            == select(latest.date)
            .where(latest.account_id == Account.id)
            .order_by(latest.date.desc())
            .limit(1)
            .scalar_subquery(),
        )
        .order_by(Account.id)
    ).all()
    out = []
    for account_id, snap in rows:
        cents = snap.available_cents if snap.available_cents is not None else snap.current_cents
        out.append((refs[account_id], cents or 0, snap.date))
    return out


def everyday_spending(session: Session, today: dt.date) -> Spending:
    """Average daily net spend, without bills/rent already listed as obligations."""
    end = today - dt.timedelta(days=1)
    first_txn = session.scalar(
        select(Transaction.date)
        .where(Transaction.removed_at.is_(None))
        .order_by(Transaction.date)
        .limit(1)
    )
    if first_txn is None or first_txn > end:
        return Spending(0, 0, 0, None, None)
    start = max(end - dt.timedelta(days=SPEND_WINDOW_DAYS - 1), first_txn)
    listed = set()
    for key in session.scalars(
        select(Obligation.detect_key).where(
            Obligation.status == "active", Obligation.detect_key.like("out:%")
        )
    ):
        m = _PAYEE_KEY.match(key or "")
        if m:
            listed.add((int(m.group(1)), m.group(2)))

    # Same definition of spend as every other tool (v_ledger): net of refunds,
    # transfers excluded, possible Venmo/PayPal reimbursements not netted.
    rows = _rows(
        session,
        """
        SELECT account_id, amount_cents, merchant_name, raw_name
        FROM v_ledger
        WHERE kind IN ('spend', 'refund') AND NOT is_possible_reimbursement
          AND pending = FALSE AND date >= :start AND date <= :end
        """,
        start=start.isoformat(),
        end=end.isoformat(),
    )
    total = sum(
        int(r["amount_cents"])
        for r in rows
        if (r["account_id"], payee_key(r["merchant_name"], r["raw_name"])) not in listed
    )
    days = (end - start).days + 1
    per_day = max(math.ceil(total / days), 0)
    return Spending(per_day, days, total, start, end)


def safety_floor(session: Session, now: dt.datetime) -> tuple[int, str]:
    for fact in profile.active_facts(session, now, "preferences"):
        if fact.subject == FLOOR_SUBJECT:
            cents = dollars_in(fact.fact)
            if cents is not None:
                return cents, f"{profile.approved_label(fact)} fact #{fact.id}: {fact.fact}"
    return 0, "none set (0); the owner can add one with `sync.cli facts add`"


def _planned(
    session: Session, now: dt.datetime, today: dt.date, end: dt.date
) -> tuple[list[Event], list[str]]:
    events, skipped = [], []
    facts: list[ProfileFact] = profile.active_facts(session, now, "planned_expenses")
    for fact in facts:
        if fact.event_date is None or not today <= fact.event_date <= end:
            continue
        cents = dollars_in(fact.fact)
        if cents is None:
            skipped.append(f"planned expense fact #{fact.id} has no dollar amount: {fact.fact}")
            continue
        events.append(
            Event(
                fact.event_date,
                cents,
                fact.fact,
                f"{profile.approved_label(fact)} planned expense #{fact.id}",
            )
        )
    return events, skipped


def _missing_obligations(
    session: Session, occurrences: list[Occurrence], end: dt.date
) -> list[str]:
    """Say so when the projection has no income (or nothing at all) to work with.

    Without expected income the forecast only ever goes down, which is cautious
    but can make a "no" look certain when it isn't; Claude should tell the owner.
    """
    kinds = list(session.scalars(select(Obligation.kind).where(Obligation.status == "active")))
    if not kinds:
        return [
            "no bills, rent, card payments or income are on file, so only everyday "
            "spending is projected; obligations are detected after a few repeating "
            "transactions (`sync.cli obligations detect`) or the owner can add them "
            "(`sync.cli obligations add`)"
        ]
    if any(o.is_income for o in occurrences):
        return []
    if "income" in kinds:
        return [f"no income is expected by {end}, so none is counted in this window"]
    return [
        "no expected income is on file, so the forecast assumes no money comes in; "
        "paychecks are detected after a few regular deposits, or the owner can add "
        "one (`sync.cli obligations add`)"
    ]


def forecast(
    session: Session,
    now: dt.datetime,
    days: int,
    *,
    purchase_cents: int | None = None,
    purchase_date: dt.date | None = None,
    floor_cents: int | None = None,
) -> Forecast:
    """Project cash day by day from today through ``today + days``."""
    today = now.date()
    end = today + dt.timedelta(days=days)
    up = upcoming(session, today, days)
    events: list[Event] = []
    not_counted: list[str] = []
    for o in up.occurrences:
        ob = o.obligation
        what = ob.label or ("card payment" if ob.kind == "card_statement" else ob.kind)
        if o.late and o.is_income:
            not_counted.append(
                f"{what} expected {o.date} hasn't arrived; not counted until it shows up"
            )
            continue
        events.append(
            Event(
                today if o.late else o.date,
                o.amount_cents,
                what,
                f"obligation #{ob.id}",
                account=o.pay_from if ob.kind == "card_statement" and o.pay_from else o.account,
                payee=ob.merchant,
                note=f"expected {o.date}, not seen yet" if o.late else None,
            )
        )
    for ref, owed in up.unscheduled_cards:
        events.append(
            Event(today, owed, f"{ref} payment", "card balance owed, due date unknown", ref)
        )
    not_counted += _missing_obligations(session, up.occurrences, end)
    planned, skipped = _planned(session, now, today, end)
    events += planned
    not_counted += skipped
    events.sort(key=lambda e: (e.date, e.amount_cents < 0))

    if floor_cents is None:
        floor, floor_source = safety_floor(session, now)
    else:
        floor, floor_source = floor_cents, "given in the question"
    spending = everyday_spending(session, today)
    accounts = cash_accounts(session)
    cash = sum(c for _, c, _ in accounts)
    series = []
    by_day: dict[dt.date, int] = {}
    for e in events:
        by_day[e.date] = by_day.get(e.date, 0) + e.amount_cents
    for n in range(days + 1):
        day = today + dt.timedelta(days=n)
        cash -= by_day.get(day, 0) + (spending.per_day_cents if n else 0)
        series.append((day, cash))
    purchase = None
    if purchase_cents is not None:
        on = purchase_date or today
        purchase = Event(on, purchase_cents, "planned purchase", "the question")
    if spending.window_days < MIN_SPEND_HISTORY_DAYS:
        not_counted.append(
            f"only {spending.window_days} days of history for everyday spending; "
            "the daily estimate may be off"
        )
    return Forecast(
        start=today,
        end=end,
        cash_accounts=accounts,
        spending=spending,
        floor_cents=floor,
        floor_source=floor_source,
        events=events,
        series=series,
        not_counted=not_counted,
        purchase=purchase,
    )
