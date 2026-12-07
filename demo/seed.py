"""Deterministic demo data: 24 months of invented history on the real schema.

Everything here is made up: the person, the employer, the landlord, the banks'
names, every amount. The same ``today`` always gives the same database (fixed
random seeds, one per stream), and the history always ends on ``today`` so the
dashboard and Claude's tools look current.

What it exercises:

- biweekly pay with a raise after a year, rent (raised at the lease renewal),
  utilities, tuition twice a year, everyday card spending, a merchant refund
- a card paid in full every month from checking (card_payment) and a card
  payment with no bank side (card_payment_one_sided, in the review queue)
- a monthly move to savings (internal) and a monthly brokerage contribution
  (brokerage → investment), with holdings, buys and dividends at the brokerage
- a trip paid on the card, friends paying back on Venmo (possible
  reimbursements) and the Venmo cash-out paired with the bank deposit (p2p)
- Venmo payments funded from checking (p2p_funding) and a Venmo cash-out from
  before the bank's history starts (p2p_cashout_before_history, review queue)
- a check and a deposit of the same amount with no transfer signal (a
  possible pair in the review queue)
- subscriptions: one price increase, one new, one stopped, plus steady ones
- an approved safety floor and pay fact, and two pending facts from Claude
- one pending card charge

Balances are derived from the transactions, so reconciliation passes.
Amounts are cents, positive = money out (Plaid convention).
"""

from __future__ import annotations

import calendar
import datetime as dt
import math
import random
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from db import profile
from db.migrate import upgrade_to_head
from db.models import (
    Account,
    BalanceSnapshot,
    Holding,
    Institution,
    InvestmentTxn,
    Item,
    Security,
    Transaction,
)
from db.session import make_engine, make_session_factory
from sync.obligations import detect_obligations
from sync.reconcile import reconcile_all
from sync.rules.ledger import apply_ledger_rules

SEED = 4518
DEMO_FILE = "demo.db"
ID_PREFIX = "demo_"  # every Plaid-style id in the demo starts with this
MONTHS = 24
VENMO_EARLIER_DAYS = 45  # the wallet's history starts before the banks'

# (institution, account name, type, subtype, mask)
ACCOUNTS = {
    "chk": ("Harbor Credit Union", "Everyday Checking", "depository", "checking", "1111"),
    "sav": ("Harbor Credit Union", "High-Yield Savings", "depository", "savings", "1112"),
    "card": ("Riverside Bank", "Riverside Rewards Card", "credit", "credit card", "2222"),
    "venmo": ("Venmo", "Venmo", "depository", "checking", None),
    "fid": ("Fidelity", "Individual Brokerage", "investment", "brokerage", "3333"),
}
OPENING_CENTS = {"chk": 520_000, "sav": 800_000, "card": 0, "venmo": 0}
CARD_LIMIT_CENTS = 800_000

PAY_CENTS = 268_000
PAY_AFTER_RAISE_CENTS = 284_000
RENT_CENTS = 185_000
RENT_AFTER_RENEWAL_CENTS = 192_500
TUITION_CENTS = 397_500
SAVINGS_MOVE_CENTS = 50_000
CONTRIBUTION_CENTS = 40_000
BUYS = (("VTI", 28_000), ("VXUS", 12_000))  # how each contribution is invested

STREAMFLIX_CENTS = 1_199
STREAMFLIX_NEW_CENTS = 1_349  # the latest charge: a price increase
SOUNDWAVE_CENTS = 1_099
SOUNDWAVE_STOPPED_DAYS = 60  # no charge in the last 60 days: stopped
GYM_CENTS = 2_900  # new: charged on the 15th of the last two months
GYM_DAY = 15

TRIP_DAYS_AGO = 240
TRIP_SHARE_CENTS = 20_413  # each friend's share, paid back on Venmo
CHECK_PAIR_CENTS = 42_500  # check out, deposit in: a possible pair
ONE_SIDED_PAYMENT_CENTS = 15_000
REFUND_CENTS = 4_800

# (ticker, name, type, is_cash_equivalent, starting price in cents)
SECURITIES = {
    "VTI": ("Total Stock Market ETF", "etf", False, 24_000.0),
    "VXUS": ("Total International Stock ETF", "etf", False, 5_800.0),
    "SPAXX": ("Government Money Market", "mutual fund", True, 100.0),
}
DIVIDEND_MONTHS = (3, 6, 9, 12)
DIVIDEND_SHARE = 0.0035  # of the VTI position, each quarter

# Card spending: (chance per day, description, merchant, PFC detail, low, high cents)
EVERYDAY = (
    (2 / 7, "GREENLEAF MARKET #0412", "Greenleaf Market", "FOOD_AND_DRINK_GROCERIES",
     3_500, 14_000),
    (0.15, "LUCKY NOODLE HOUSE", "Lucky Noodle House", "FOOD_AND_DRINK_RESTAURANT", 1_400, 4_800),
    (0.12, "CORNER TAQUERIA", "Corner Taqueria", "FOOD_AND_DRINK_RESTAURANT", 1_100, 3_200),
    (0.25, "BLUE DOOR CAFE", "Blue Door Cafe", "FOOD_AND_DRINK_COFFEE", 450, 900),
    (1 / 7, "SUNRISE FUEL 0098", "Sunrise Fuel", "TRANSPORTATION_GAS", 3_500, 6_200),
    (0.08, "NORTHSTAR GOODS", "Northstar Goods",
     "GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE", 1_800, 15_000),
)  # fmt: skip

# Fixed card charges: (day of month, description, merchant, PFC detail, cents)
MONTHLY_CARD = (
    (5, "BLUEWAVE INTERNET", "Bluewave Internet",
     "RENT_AND_UTILITIES_INTERNET_AND_CABLE", 6_500),
    (14, "CLOUDBOX STORAGE", "Cloudbox", "GENERAL_SERVICES_OTHER_GENERAL_SERVICES", 299),
    (18, "CLEARLINE WIRELESS", "Clearline Wireless", "RENT_AND_UTILITIES_TELEPHONE", 4_500),
)  # fmt: skip


class DemoError(RuntimeError):
    """The demo database can't be built where it was asked to be."""


@dataclass(frozen=True)
class Row:
    """One transaction before it becomes a ``Transaction``."""

    key: str
    date: dt.date
    cents: int
    desc: str
    merchant: str | None = None
    detail: str | None = None  # PFC detailed; the primary is derived from it
    pending: bool = False

    @property
    def primary(self) -> str | None:
        if self.detail is None:
            return None
        for prefix in PFC_PRIMARIES:
            if self.detail.startswith(prefix + "_") or self.detail == prefix:
                return prefix
        raise ValueError(f"unknown PFC {self.detail}")


PFC_PRIMARIES = (
    "FOOD_AND_DRINK",
    "GENERAL_MERCHANDISE",
    "GENERAL_SERVICES",
    "RENT_AND_UTILITIES",
    "TRANSPORTATION",
    "ENTERTAINMENT",
    "TRAVEL",
    "INCOME",
    "LOAN_PAYMENTS",
    "TRANSFER_IN",
    "TRANSFER_OUT",
)


def history_start(today: dt.date) -> dt.date:
    """First day of the bank history: the 1st of the month ``MONTHS - 1`` months back."""
    return _month(today.replace(day=1), -(MONTHS - 1))


def _month(first: dt.date, n: int) -> dt.date:
    index = first.year * 12 + first.month - 1 + n
    return dt.date(index // 12, index % 12 + 1, 1)


def _on(first: dt.date, day: int) -> dt.date:
    """``day`` of ``first``'s month, clamped to the month's last day."""
    return first.replace(day=min(day, calendar.monthrange(first.year, first.month)[1]))


def _rng(stream: str) -> random.Random:
    return random.Random(f"{SEED}:{stream}")  # str seeds are stable across runs


@dataclass
class Ledger:
    """Collects rows; a group of rows is kept only if none is in the future."""

    today: dt.date
    rows: list[Row] = field(default_factory=list)

    def add(self, *rows: Row) -> bool:
        if any(r.date > self.today for r in rows):
            return False
        self.rows.extend(rows)
        return True

    def posted(self, key: str, through: dt.date) -> int:
        return sum(
            r.cents for r in self.rows if r.key == key and not r.pending and r.date <= through
        )


def build_ledger(today: dt.date) -> Ledger:
    """Every transaction of the demo, ending on ``today``."""
    led = Ledger(today)
    start = history_start(today)
    months = []
    m = start
    while m <= today:
        months.append(m)
        m = _month(m, 1)
    renewal = _month(start, 12)
    _income(led, start, renewal)
    _bills(led, months, renewal)
    _everyday(led, start)
    _subscriptions(led, months)
    _venmo(led, start)
    _one_offs(led)
    _card_payments(led, months)  # last: pays what the card owes
    led.rows.sort(key=lambda r: (r.date, r.key, r.desc, r.cents))
    return led


def _income(led: Ledger, start: dt.date, raise_on: dt.date) -> None:
    day = start + dt.timedelta(days=(4 - start.weekday()) % 7)  # first Friday
    while day <= led.today:
        cents = PAY_AFTER_RAISE_CENTS if day >= raise_on else PAY_CENTS
        led.add(Row("chk", day, -cents, "NORTHWIND LABS PAYROLL PPD", None, "INCOME_WAGES"))
        day += dt.timedelta(days=14)


def _bills(led: Ledger, months: list[dt.date], renewal: dt.date) -> None:
    rng = _rng("bills")
    for m in months:
        rent = RENT_AFTER_RENEWAL_CENTS if m >= renewal else RENT_CENTS
        led.add(Row("chk", m, rent, "MAPLE PROPERTY MGMT WEBPAY", None, "RENT_AND_UTILITIES_RENT"))
        led.add(
            Row("chk", _on(m, 12), rng.randint(6_000, 14_000), "PACIFIC POWER & GAS",
                "Pacific Power & Gas", "RENT_AND_UTILITIES_GAS_AND_ELECTRICITY")
        )  # fmt: skip
        led.add(
            Row("chk", _on(m, 16), SAVINGS_MOVE_CENTS, "ONLINE TRANSFER TO SAVINGS 1112",
                None, "TRANSFER_OUT_SAVINGS"),
            Row("sav", _on(m, 16), -SAVINGS_MOVE_CENTS, "ONLINE TRANSFER FROM CHECKING 1111",
                None, "TRANSFER_IN_SAVINGS"),
        )  # fmt: skip
        led.add(
            Row("chk", _on(m, 26), CONTRIBUTION_CENTS, "FID BKG SVC LLC MONEYLINE", None,
                "TRANSFER_OUT_INVESTMENT_AND_RETIREMENT_FUNDS"),
            Row("fid", _on(m, 27), -CONTRIBUTION_CENTS, "CONTRIBUTION", None,
                "TRANSFER_IN_INVESTMENT_AND_RETIREMENT_FUNDS"),
        )  # fmt: skip
        led.add(
            Row("sav", _on(m, 31), -rng.randint(1_800, 2_600), "DIVIDEND/INTEREST", None,
                "INCOME_INTEREST_EARNED")
        )  # fmt: skip
        if m.month in (1, 8):
            day = 8 if m.month == 1 else 20
            led.add(
                Row("chk", _on(m, day), TUITION_CENTS, "STATE UNIVERSITY BURSAR", None,
                    "GENERAL_SERVICES_EDUCATION")
            )  # fmt: skip


def _everyday(led: Ledger, start: dt.date) -> None:
    rng = _rng("everyday")
    day = start
    while day < led.today:  # today's charges haven't posted yet
        for chance, desc, merchant, detail, low, high in EVERYDAY:
            if rng.random() < chance:
                led.add(Row("card", day, rng.randint(low, high), desc, merchant, detail))
        day += dt.timedelta(days=1)
    yesterday = led.today - dt.timedelta(days=1)
    led.add(
        Row("card", yesterday, 2_340, "CORNER TAQUERIA", "Corner Taqueria",
            "FOOD_AND_DRINK_RESTAURANT", pending=True)
    )  # fmt: skip


def _subscriptions(led: Ledger, months: list[dt.date]) -> None:
    today = led.today
    streamflix = [_on(m, 9) for m in months if _on(m, 9) <= today]
    for m in months:
        for day, desc, merchant, detail, cents in MONTHLY_CARD:
            led.add(Row("card", _on(m, day), cents, desc, merchant, detail))
        sf = _on(m, 9)
        cents = STREAMFLIX_NEW_CENTS if streamflix and sf == streamflix[-1] else STREAMFLIX_CENTS
        led.add(
            Row("card", sf, cents, "STREAMFLIX.COM", "Streamflix", "ENTERTAINMENT_TV_AND_MOVIES")
        )
        sw = _on(m, 3)
        if sw <= today - dt.timedelta(days=SOUNDWAVE_STOPPED_DAYS):
            led.add(
                Row("card", sw, SOUNDWAVE_CENTS, "SOUNDWAVE MUSIC", "Soundwave",
                    "ENTERTAINMENT_MUSIC_AND_AUDIO")
            )  # fmt: skip
    latest = _on(today.replace(day=1), GYM_DAY)
    if latest > today:
        latest = _on(_month(today.replace(day=1), -1), GYM_DAY)
    for gym_day in (_on(_month(latest, -1), GYM_DAY), latest):
        led.add(
            Row("card", gym_day, GYM_CENTS, "FITLOOP GYM", "FitLoop",
                "GENERAL_SERVICES_OTHER_GENERAL_SERVICES")
        )  # fmt: skip


def _venmo(led: Ledger, start: dt.date) -> None:
    today = led.today
    early = start - dt.timedelta(days=VENMO_EARLIER_DAYS)
    # Before the banks' history: a friend pays, the money is cashed out (one-sided).
    led.add(Row("venmo", early + dt.timedelta(days=5), -6_000, "Taylor Brooks paid you"))
    led.add(Row("venmo", early + dt.timedelta(days=9), -8_500, "Chris Novak paid you"))
    led.add(
        Row("venmo", early + dt.timedelta(days=20), 6_000, "Standard transfer", None,
            "TRANSFER_OUT_ACCOUNT_TRANSFER")
    )  # fmt: skip
    # The trip: the card pays, two friends pay their share back, the money is cashed out.
    trip = today - dt.timedelta(days=TRIP_DAYS_AGO)
    led.add(
        Row("card", trip - dt.timedelta(days=21), 48_620, "SKYLINE AIRWAYS 0271", "Skyline Airways",
            "TRAVEL_FLIGHTS"),
        Row("card", trip + dt.timedelta(days=1), 18_390, "HARBOR GRILL", "Harbor Grill",
            "FOOD_AND_DRINK_RESTAURANT"),
        Row("card", trip + dt.timedelta(days=2), 61_240, "BAYVIEW HOTEL", "Bayview Hotel",
            "TRAVEL_LODGING"),
        Row("venmo", trip + dt.timedelta(days=3), -TRIP_SHARE_CENTS, "Jamie Rivera paid you"),
        Row("venmo", trip + dt.timedelta(days=4), -TRIP_SHARE_CENTS, "Morgan Lee paid you"),
        Row("venmo", trip + dt.timedelta(days=6), 2 * TRIP_SHARE_CENTS, "Standard transfer",
            None, "TRANSFER_OUT_ACCOUNT_TRANSFER"),
        Row("chk", trip + dt.timedelta(days=7), -2 * TRIP_SHARE_CENTS, "VENMO CASHOUT", None,
            "TRANSFER_IN_ACCOUNT_TRANSFER"),
    )  # fmt: skip
    # Venmo payments funded from checking: the payment is the spending.
    for ago, cents, who in ((150, 3_200, "Alex Rivera"), (55, 4_150, "Sam Okafor")):
        day = today - dt.timedelta(days=ago)
        led.add(
            Row("venmo", day, cents, f"Payment to {who}"),
            Row("chk", day, cents, "VENMO PAYMENT 1029384756", None,
                "TRANSFER_OUT_ACCOUNT_TRANSFER"),
        )  # fmt: skip
    led.add(Row("venmo", today - dt.timedelta(days=12), -3_250, "Sam Okafor paid you"))


def _one_offs(led: Ledger) -> None:
    today = led.today
    led.add(
        Row("card", today - dt.timedelta(days=36), 9_650, "NORTHSTAR GOODS", "Northstar Goods",
            "GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE"),
        Row("card", today - dt.timedelta(days=33), -REFUND_CENTS, "NORTHSTAR GOODS RETURN",
            "Northstar Goods", "GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE"),
    )  # fmt: skip
    # Paid from an account that isn't linked: a card payment with no bank side.
    led.add(
        Row("card", today - dt.timedelta(days=47), -ONE_SIDED_PAYMENT_CENTS,
            "PAYMENT - THANK YOU", None, "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT")
    )  # fmt: skip
    # Same amount out of checking and into savings, no transfer signal: a possible pair.
    led.add(
        Row("chk", today - dt.timedelta(days=20), CHECK_PAIR_CENTS, "CHECK 1043"),
        Row("sav", today - dt.timedelta(days=19), -CHECK_PAIR_CENTS, "BRANCH DEPOSIT"),
    )


def _card_payments(led: Ledger, months: list[dt.date]) -> None:
    """Checking pays the card's balance as of the 20th, on the 22nd (card side the 23rd)."""
    for m in months:
        owed = led.posted("card", _on(m, 20))
        if owed <= 0:
            continue
        led.add(
            Row("chk", _on(m, 22), owed, "RIVERSIDE CARD ONLINE PMT", None,
                "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"),
            Row("card", _on(m, 23), -owed, "PAYMENT - THANK YOU", None,
                "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"),
        )  # fmt: skip


# --- brokerage --------------------------------------------------------------------


@dataclass
class Position:
    quantity: float = 0.0
    basis_cents: int = 0


@dataclass(frozen=True)
class Activity:
    date: dt.date
    type: str
    subtype: str
    ticker: str | None
    cents: int  # + = cash out of the account


@dataclass
class Brokerage:
    """Prices, activity and holdings snapshots for the demo brokerage account."""

    activity: list[Activity] = field(default_factory=list)
    holdings: dict[dt.date, list[tuple[str, float, int, int]]] = field(default_factory=dict)
    values: dict[dt.date, int] = field(default_factory=dict)  # account value per day


def build_brokerage(led: Ledger) -> Brokerage:
    """Invest each contribution the day it lands; quarterly dividends go to the cash fund."""
    rng = _rng("market")
    start = history_start(led.today)
    contributions = {r.date for r in led.rows if r.key == "fid"}
    price = {t: s[3] for t, s in SECURITIES.items()}
    pos = {t: Position() for t in SECURITIES}
    out = Brokerage()
    day = start
    while day <= led.today:
        price["VTI"] *= math.exp(rng.gauss(0.0003, 0.009))
        price["VXUS"] *= math.exp(rng.gauss(0.0002, 0.009))
        if day in contributions:
            out.activity.append(Activity(day, "cash", "contribution", None, -CONTRIBUTION_CENTS))
            for ticker, cents in BUYS:
                pos[ticker].quantity += cents / price[ticker]
                pos[ticker].basis_cents += cents
                out.activity.append(Activity(day, "buy", "buy", ticker, cents))
        if day.month in DIVIDEND_MONTHS and day.day == 28 and pos["VTI"].quantity:
            cents = round(pos["VTI"].quantity * price["VTI"] * DIVIDEND_SHARE)
            out.activity.append(Activity(day, "cash", "dividend", "VTI", -cents))
            out.activity.append(Activity(day, "buy", "buy", "SPAXX", cents))
            pos["SPAXX"].quantity += cents / 100
            pos["SPAXX"].basis_cents += cents
        rows = [
            (t, round(p.quantity, 6), round(p.quantity * price[t]), p.basis_cents)
            for t, p in pos.items()
            if p.quantity
        ]
        out.values[day] = sum(r[2] for r in rows)
        month_end = (day + dt.timedelta(days=1)).day == 1
        if rows and (month_end or day == led.today):
            out.holdings[day] = rows
        day += dt.timedelta(days=1)
    return out


# --- writing it ---------------------------------------------------------------------


def _snapshots(led: Ledger, key: str, acct_type: str) -> list[tuple[dt.date, int]]:
    rows = sorted((r for r in led.rows if r.key == key and not r.pending), key=lambda r: r.date)
    if not rows:
        return []
    sign = -1 if acct_type == "depository" else 1
    balance = OPENING_CENTS[key]
    out = []
    i = 0
    day = min(rows[0].date, history_start(led.today)) if key != "venmo" else rows[0].date
    while day <= led.today:
        while i < len(rows) and rows[i].date <= day:
            balance += sign * rows[i].cents
            i += 1
        out.append((day, balance))
        day += dt.timedelta(days=1)
    return out


def populate(session: Session, today: dt.date, zone: ZoneInfo) -> None:
    """Write the whole demo into an empty, migrated database. The caller commits."""
    now = dt.datetime.combine(today, dt.time(10, 0), zone)
    synced = now.astimezone(dt.UTC) - dt.timedelta(minutes=30)
    led = build_ledger(today)
    broker = build_brokerage(led)

    items: dict[str, Item] = {}
    accounts: dict[str, Account] = {}
    for key, (inst_name, name, acct_type, subtype, mask) in ACCOUNTS.items():
        slug = inst_name.lower().replace(" ", "_")
        if inst_name not in items:
            inst = Institution(plaid_institution_id=f"{ID_PREFIX}ins_{slug}", name=inst_name)
            session.add(inst)
            session.flush()
            item = Item(
                institution_id=inst.id,
                plaid_item_id=f"{ID_PREFIX}item_{slug}",
                plaid_env="sandbox",
                products=["investments"] if acct_type == "investment" else ["transactions"],
                consented_at=synced - dt.timedelta(days=MONTHS * 31),
                last_synced_at=synced,
            )
            session.add(item)
            session.flush()
            items[inst_name] = item
        acct = Account(
            item_id=items[inst_name].id,
            plaid_account_id=f"{ID_PREFIX}acct_{key}",
            name=name,
            type=acct_type,
            subtype=subtype,
            mask=mask,
        )
        session.add(acct)
        session.flush()
        accounts[key] = acct

    for n, r in enumerate(led.rows, 1):
        session.add(
            Transaction(
                account_id=accounts[r.key].id,
                plaid_transaction_id=f"{ID_PREFIX}txn_{n:05d}",
                date=r.date,
                authorized_date=r.date,
                amount_cents=r.cents,
                raw_name=r.desc,
                merchant_name=r.merchant,
                plaid_pfc_primary=r.primary,
                plaid_pfc_detailed=r.detail,
                payment_channel="online",
                pending=r.pending,
            )
        )

    for key in ("chk", "sav", "card", "venmo"):
        acct_type = ACCOUNTS[key][2]
        for day, cents in _snapshots(led, key, acct_type):
            credit = acct_type == "credit"
            session.add(
                BalanceSnapshot(
                    account_id=accounts[key].id,
                    date=day,
                    current_cents=cents,
                    available_cents=CARD_LIMIT_CENTS - cents if credit else cents,
                    limit_cents=CARD_LIMIT_CENTS if credit else None,
                )
            )
    _write_brokerage(session, accounts["fid"], broker)
    session.flush()

    apply_ledger_rules(session, categories=False)
    _facts(session, today, now, zone)
    detect_obligations(session, today, now.astimezone(dt.UTC))
    reconcile_all(session, today, now.astimezone(dt.UTC))


def _write_brokerage(session: Session, fid: Account, broker: Brokerage) -> None:
    secs: dict[str, int] = {}
    for ticker, (name, type_, cash, _price) in SECURITIES.items():
        sec = Security(
            plaid_security_id=f"{ID_PREFIX}sec_{ticker.lower()}",
            ticker=ticker,
            name=name,
            type=type_,
            is_cash_equivalent=cash,
        )
        session.add(sec)
        session.flush()
        secs[ticker] = sec.id
    for day, rows in broker.holdings.items():
        for ticker, qty, value, basis in rows:
            session.add(
                Holding(
                    account_id=fid.id,
                    security_id=secs[ticker],
                    date=day,
                    quantity=qty,
                    value_cents=value,
                    cost_basis_cents=basis,
                )
            )
    for n, a in enumerate(broker.activity, 1):
        session.add(
            InvestmentTxn(
                account_id=fid.id,
                security_id=secs[a.ticker] if a.ticker else None,
                plaid_investment_transaction_id=f"{ID_PREFIX}inv_{n:04d}",
                date=a.date,
                name=a.subtype.upper() if a.ticker is None else f"{a.subtype.upper()} {a.ticker}",
                type=a.type,
                subtype=a.subtype,
                amount_cents=a.cents,
            )
        )
    first = min((d for d, v in broker.values.items() if v), default=None)
    for day, value in broker.values.items():
        if first is not None and day >= first:
            session.add(BalanceSnapshot(account_id=fid.id, date=day, current_cents=value))


def _facts(session: Session, today: dt.date, now: dt.datetime, zone: ZoneInfo) -> None:
    profile.add_owner_fact(
        session,
        topic="preferences",
        subject="safety_floor",
        fact="Keep at least $5,000 across checking and savings.",
        now=now,
        zone=zone,
    )
    profile.add_owner_fact(
        session,
        topic="income",
        subject="paycheck",
        fact="Paid every other Friday by Northwind Labs.",
        now=now,
        zone=zone,
    )
    profile.propose(
        session,
        topic="goals",
        subject="emergency_fund",
        fact="Wants $20,000 in savings by the end of next year.",
        confidence="medium",
        now=now,
        zone=zone,
        source="demo conversation",
    )
    profile.propose(
        session,
        topic="planned_expenses",
        subject="laptop",
        fact="A new laptop, about $1,400.",
        confidence="high",
        now=now,
        zone=zone,
        event_date=today + dt.timedelta(days=25),
        source="demo conversation",
    )


# --- the guarded entry point -----------------------------------------------------------


def is_demo_database(path: Path) -> bool:
    """True if ``path`` is a database this module built (every Item is a demo Item)."""
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error:
        return False
    try:
        rows = con.execute("SELECT plaid_item_id, plaid_env FROM items").fetchall()
    except sqlite3.Error:
        return False
    finally:
        con.close()
    return bool(rows) and all(i.startswith(ID_PREFIX) and env == "sandbox" for i, env in rows)


def build_demo_db(path: Path, today: dt.date, zone: ZoneInfo, *, replace: bool = False) -> str:
    """Build the demo database at ``path`` (must be named demo.db). Returns its URL.

    With ``replace``, an existing file is rebuilt only if it is itself a demo
    database: real data is never overwritten (CLAUDE.md §11, §15).
    """
    path = path.resolve()
    if path.name != DEMO_FILE:
        raise DemoError(f"the demo database must be named {DEMO_FILE}, not {path.name}")
    if path.exists():
        if not replace:
            raise DemoError(f"{path} already exists")
        if not is_demo_database(path):
            raise DemoError(f"{path} is not a demo database; refusing to replace it")
        for extra in (path, path.with_name(path.name + "-wal"), path.with_name(path.name + "-shm")):
            extra.unlink(missing_ok=True)
    url = f"sqlite:///{path}"
    upgrade_to_head(url)
    engine = make_engine(url)
    try:
        with make_session_factory(engine)() as session:
            populate(session, today, zone)
            session.commit()
    finally:
        engine.dispose()
    return url
