"""Investment holdings and activity (CLAUDE.md §8.2 ``get_holdings``).

Each investment account's positions are read from its most recent holdings
snapshot (every sync stores the day's positions). The arithmetic is done here:
values, cost basis, unrealized gain, allocation by security type, and a
12-month summary of investment activity.

Gain is only computed where the institution reports cost basis; cash and
money-market positions have no gain. Buys and sells of cash equivalents
(Fidelity's core sweep fund, for example) are left out of the activity
totals because they are just cash moving inside the account.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from db.models import Account, BalanceSnapshot, Holding, InvestmentTxn, Item, Security
from db.queries.obligations import AccountRef, account_refs

ACTIVITY_DAYS = 365
INVESTMENT_TYPES = ("investment", "brokerage")
_TICKER = re.compile(r"^[A-Z0-9][A-Z0-9.\-/]{0,11}$")


def pct(part: int, whole: int | None) -> float | None:
    """``part`` as a percentage of ``whole``, 2 decimals (None when whole is 0/None)."""
    return round(100 * part / whole, 2) if whole else None


def display_ticker(value: str | None) -> str | None:
    """Tickers are short codes; anything else is withheld (it would be free text)."""
    return value if value and _TICKER.match(value) else None


INCOME_SUBTYPES = frozenset(
    {
        "dividend",
        "qualified dividend",
        "non-qualified dividend",
        "interest",
        "long-term capital gain",
        "short-term capital gain",
    }
)


@dataclass(frozen=True)
class Position:
    account: AccountRef
    ticker: str | None
    name: str | None  # third-party text
    type: str
    quantity: float
    value_cents: int
    cost_basis_cents: int | None
    is_cash: bool

    @property
    def gain_cents(self) -> int | None:
        if self.is_cash or self.cost_basis_cents is None:
            return None
        return self.value_cents - self.cost_basis_cents

    @property
    def gain_pct(self) -> float | None:
        gain = self.gain_cents
        return pct(gain, self.cost_basis_cents) if gain is not None else None

    @property
    def price(self) -> float | None:
        """Dollars per share/unit, from value and quantity (None for zero quantity)."""
        return round(self.value_cents / 100 / self.quantity, 4) if self.quantity else None


@dataclass(frozen=True)
class AccountHoldings:
    account: AccountRef
    date: dt.date
    value_cents: int
    balance_cents: int | None  # the account's own reported balance, to compare


@dataclass
class Activity:
    """Cash amounts (all positive) over ``start``..``end``."""

    start: dt.date
    end: dt.date
    money_added_cents: int = 0
    money_withdrawn_cents: int = 0
    dividends_interest_cents: int = 0
    bought_cents: int = 0
    sold_cents: int = 0
    fees_cents: int = 0
    transactions: int = 0


@dataclass
class Portfolio:
    accounts: list[AccountHoldings]
    positions: list[Position]  # largest first
    activity: Activity
    allocation: dict[str, int] = field(default_factory=dict)  # type → cents

    @property
    def value_cents(self) -> int:
        return sum(p.value_cents for p in self.positions)

    @property
    def with_basis(self) -> list[Position]:
        return [p for p in self.positions if p.gain_cents is not None]

    @property
    def cost_basis_cents(self) -> int:
        return sum(p.cost_basis_cents or 0 for p in self.with_basis)

    @property
    def gain_cents(self) -> int:
        return sum(p.gain_cents or 0 for p in self.with_basis)

    @property
    def gain_pct(self) -> float | None:
        return pct(self.gain_cents, self.cost_basis_cents)

    @property
    def basis_unknown_cents(self) -> int:
        """Value of non-cash positions whose cost basis the institution didn't report."""
        return sum(
            p.value_cents for p in self.positions if not p.is_cash and p.cost_basis_cents is None
        )


def _latest_dates(session: Session, account_id: int | None) -> dict[int, dt.date]:
    query = (
        select(Holding.account_id, func.max(Holding.date))
        .join(Account, Account.id == Holding.account_id)
        .join(Item, Item.id == Account.item_id)
        .where(Account.is_hidden.is_(False), Item.status != "revoked")
        .group_by(Holding.account_id)
    )
    if account_id is not None:
        query = query.where(Holding.account_id == account_id)
    return {a: d for a, d in session.execute(query).all()}


def investment_account_ids(session: Session, account_id: int | None = None) -> list[int]:
    """Visible investment accounts on non-revoked Items (or just ``account_id``)."""
    query = (
        select(Account.id)
        .join(Item, Item.id == Account.item_id)
        .where(
            Account.is_hidden.is_(False),
            Item.status != "revoked",
            Account.type.in_(INVESTMENT_TYPES),
        )
        .order_by(Account.id)
    )
    if account_id is not None:
        query = query.where(Account.id == account_id)
    return list(session.scalars(query))


def _balance(session: Session, account_id: int) -> int | None:
    return session.scalar(
        select(BalanceSnapshot.current_cents)
        .where(BalanceSnapshot.account_id == account_id)
        .order_by(BalanceSnapshot.date.desc())
        .limit(1)
    )


def activity(session: Session, account_ids: list[int], today: dt.date) -> Activity:
    """Summarize investment transactions over the last ``ACTIVITY_DAYS`` days."""
    start = today - dt.timedelta(days=ACTIVITY_DAYS - 1)
    out = Activity(start=start, end=today)
    if not account_ids:
        return out
    rows = session.execute(
        select(InvestmentTxn, Security.is_cash_equivalent, Security.type)
        .outerjoin(Security, Security.id == InvestmentTxn.security_id)
        .where(
            InvestmentTxn.account_id.in_(account_ids),
            InvestmentTxn.date >= start,
            InvestmentTxn.date <= today,
        )
    ).all()
    for t, cash_equivalent, sec_type in rows:
        out.transactions += 1
        amount = t.amount_cents  # + = cash out of the account
        subtype = (t.subtype or "").lower()
        is_cash = bool(cash_equivalent) or sec_type == "cash"
        if t.type == "fee" or subtype in {"fee", "management fee", "account fee"}:
            out.fees_cents += abs(amount)
        elif t.type == "buy":
            if not is_cash:
                out.bought_cents += abs(amount)
        elif t.type == "sell":
            if not is_cash:
                out.sold_cents += abs(amount)
        elif t.type in {"cash", "transfer"}:
            if subtype in INCOME_SUBTYPES:
                out.dividends_interest_cents += -amount
            elif amount < 0:
                out.money_added_cents += -amount
            else:
                out.money_withdrawn_cents += amount
    return out


def portfolio(session: Session, today: dt.date, account_id: int | None = None) -> Portfolio:
    """Latest positions of every (or one) investment account, with totals."""
    dates = _latest_dates(session, account_id)
    refs = account_refs(session)
    positions: list[Position] = []
    per_account: dict[int, int] = defaultdict(int)
    for acct_id, day in sorted(dates.items()):
        rows = session.execute(
            select(Holding, Security)
            .join(Security, Security.id == Holding.security_id)
            .where(Holding.account_id == acct_id, Holding.date == day)
        ).all()
        for h, sec in rows:
            is_cash = sec.is_cash_equivalent or sec.type == "cash"
            positions.append(
                Position(
                    account=refs[acct_id],
                    ticker=sec.ticker,
                    name=sec.name,
                    type=sec.type or "other",
                    quantity=h.quantity,
                    value_cents=h.value_cents,
                    cost_basis_cents=h.cost_basis_cents,
                    is_cash=is_cash,
                )
            )
            per_account[acct_id] += h.value_cents
    positions.sort(key=lambda p: (-p.value_cents, p.ticker or ""))
    allocation: dict[str, int] = defaultdict(int)
    for p in positions:
        allocation["cash" if p.is_cash else p.type] += p.value_cents
    accounts = [
        AccountHoldings(refs[a], d, per_account[a], _balance(session, a))
        for a, d in sorted(dates.items())
    ]
    return Portfolio(
        accounts=accounts,
        positions=positions,
        # Activity covers every investment account, even one Plaid sends no positions for.
        activity=activity(
            session, sorted(set(dates) | set(investment_account_ids(session, account_id))), today
        ),
        allocation=dict(sorted(allocation.items(), key=lambda kv: -kv[1])),
    )
