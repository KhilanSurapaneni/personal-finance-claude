"""A small, fixed, fake ledger for the checked-in golden evals.

Three months (Sep 1 to Nov 20, 2026) for an invented person, built so every
number in ``golden_questions.yaml`` can be worked out by hand from the list
below. It exercises the ledger rules that matter most:

- card payments paired with the bank side (transfer, not spend)
- a checking → savings move (transfer)
- a Venmo cash-out paired with the bank deposit (transfer)
- a Fidelity contribution (investment, reported separately), and Fidelity
  holdings (an ETF with cost basis plus the core cash fund) with a buy, a
  dividend and a sweep-fund buy that activity totals must leave out
- Zelle to/from people and a payment to an unlinked card (one-sided →
  spend / income under the two-sides rule)
- a merchant refund that nets against spend and must NOT pair with a bank
  outflow of the same amount
- a possible Venmo reimbursement (reported, not netted)
- a pending charge, and two monthly recurring charges
- obligations detected from it (rent on the 1st, pay on the 15th, the card
  paid around the 16th) plus two approved profile facts (a $14,000 safety
  floor and a $600 planned expense on Dec 20) for the "can I afford" evals

No real data. Amounts are cents, positive = money out (Plaid convention).
"""

from __future__ import annotations

import datetime as dt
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
from sync.rules.ledger import apply_ledger_rules

NOW = dt.datetime(2026, 11, 20, 10, 0, tzinfo=ZoneInfo("America/Los_Angeles"))

# (institution, account name, type, mask)
ACCOUNTS = {
    "chk": ("Golden Bank", "Checking", "depository", "1001"),
    "sav": ("Golden Bank", "Savings", "depository", "1002"),
    "card": ("Golden Card", "Rewards Card", "credit", "2001"),
    "venmo": ("Venmo", "Venmo", "depository", None),
    "fid": ("Fidelity", "Brokerage", "investment", "3001"),
}

# (account, date, cents, description, merchant, pfc_primary, pfc_detailed, pending)
TXNS: tuple[tuple[str, str, int, str, str | None, str | None, str | None, bool], ...] = (
    # --- September --------------------------------------------------------
    ("chk", "2026-09-01", 150_000, "APPFOLIO RENT", None, "RENT_AND_UTILITIES",
     "RENT_AND_UTILITIES_RENT", False),
    ("card", "2026-09-05", 8_000, "TRADER JOES #123", "Trader Joe's", "FOOD_AND_DRINK",
     "FOOD_AND_DRINK_GROCERIES", False),
    ("card", "2026-09-07", 1_549, "NETFLIX.COM", "Netflix", "ENTERTAINMENT",
     "ENTERTAINMENT_TV_AND_MOVIES", False),
    ("chk", "2026-09-15", -300_000, "ACME CORP PAYROLL PPD", None, "INCOME", "INCOME_WAGES", False),
    ("chk", "2026-09-20", 9_549, "GOLDEN CARD ONLINE PMT", None, "LOAN_PAYMENTS",
     "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT", False),
    ("card", "2026-09-21", -9_549, "PAYMENT - THANK YOU", None, "LOAN_PAYMENTS",
     "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT", False),
    ("chk", "2026-09-25", 50_000, "FID BKG SVC LLC MONEYLINE", None, "TRANSFER_OUT",
     "TRANSFER_OUT_INVESTMENT_AND_RETIREMENT_FUNDS", False),
    ("fid", "2026-09-26", -50_000, "CONTRIBUTION", None, "TRANSFER_IN",
     "TRANSFER_IN_INVESTMENT_AND_RETIREMENT_FUNDS", False),
    # --- October ----------------------------------------------------------
    ("chk", "2026-10-01", 150_000, "APPFOLIO RENT", None, "RENT_AND_UTILITIES",
     "RENT_AND_UTILITIES_RENT", False),
    ("card", "2026-10-07", 1_549, "NETFLIX.COM", "Netflix", "ENTERTAINMENT",
     "ENTERTAINMENT_TV_AND_MOVIES", False),
    ("card", "2026-10-10", 42_000, "ALASKA AIR 0271234", "Alaska Airlines", "TRAVEL",
     "TRAVEL_FLIGHTS", False),
    ("chk", "2026-10-15", -300_000, "ACME CORP PAYROLL PPD", None, "INCOME", "INCOME_WAGES", False),
    # Zelle to a person: one-sided, so spend. Same amount as the refund below,
    # within 5 days, which must not turn the refund into a "card payment".
    ("chk", "2026-10-17", 12_000, "ZELLE TO JORDAN", None, "TRANSFER_OUT",
     "TRANSFER_OUT_ACCOUNT_TRANSFER", False),
    ("card", "2026-10-18", -12_000, "ALASKA AIR REFUND", "Alaska Airlines", "TRAVEL",
     "TRAVEL_FLIGHTS", False),
    ("chk", "2026-10-20", 100_000, "TRANSFER TO SAVINGS 1002", None, "TRANSFER_OUT",
     "TRANSFER_OUT_SAVINGS", False),
    ("sav", "2026-10-20", -100_000, "TRANSFER FROM CHECKING 1001", None, "TRANSFER_IN",
     "TRANSFER_IN_SAVINGS", False),
    # Zelle from a person: one-sided TRANSFER_IN money in, so income.
    ("chk", "2026-10-22", -20_000, "ZELLE FROM PAT", None, "TRANSFER_IN",
     "TRANSFER_IN_ACCOUNT_TRANSFER", False),
    ("chk", "2026-10-25", 31_549, "GOLDEN CARD ONLINE PMT", None, "LOAN_PAYMENTS",
     "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT", False),
    ("card", "2026-10-26", -31_549, "PAYMENT - THANK YOU", None, "LOAN_PAYMENTS",
     "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT", False),
    # Payment to a card that isn't linked: no other side, so spend.
    ("chk", "2026-10-28", 6_000, "APPLECARD GSBANK PAYMENT", None, "LOAN_PAYMENTS",
     "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT", False),
    # --- November (to the 20th) -------------------------------------------
    ("chk", "2026-11-01", 150_000, "APPFOLIO RENT", None, "RENT_AND_UTILITIES",
     "RENT_AND_UTILITIES_RENT", False),
    ("card", "2026-11-07", 1_549, "NETFLIX.COM", "Netflix", "ENTERTAINMENT",
     "ENTERTAINMENT_TV_AND_MOVIES", False),
    ("card", "2026-11-08", 9_000, "NOPA SAN FRANCISCO", "Nopa", "FOOD_AND_DRINK",
     "FOOD_AND_DRINK_RESTAURANT", False),
    # A friend paying back on Venmo (no Plaid label): possible reimbursement.
    ("venmo", "2026-11-09", -4_500, "Sam paid you", None, None, None, False),
    ("venmo", "2026-11-10", 4_500, "Transfer to bank", None, "TRANSFER_OUT",
     "TRANSFER_OUT_ACCOUNT_TRANSFER", False),
    ("chk", "2026-11-11", -4_500, "VENMO CASHOUT", None, "TRANSFER_IN",
     "TRANSFER_IN_ACCOUNT_TRANSFER", False),
    ("chk", "2026-11-14", -300_000, "ACME CORP PAYROLL PPD", None, "INCOME", "INCOME_WAGES", False),
    ("chk", "2026-11-15", 10_549, "GOLDEN CARD ONLINE PMT", None, "LOAN_PAYMENTS",
     "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT", False),
    ("card", "2026-11-16", -10_549, "PAYMENT - THANK YOU", None, "LOAN_PAYMENTS",
     "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT", False),
    ("card", "2026-11-19", 2_000, "LYFT *RIDE", "Lyft", "TRANSPORTATION",
     "TRANSPORTATION_TAXIS_AND_RIDE_SHARES", True),
)  # fmt: skip

# Balance snapshots: account → {date: current cents}. Credit = amount owed.
SNAPSHOTS = {
    "chk": {"2026-09-30": 500_000, "2026-10-31": 520_000, "2026-11-20": 610_000},
    "sav": {"2026-09-30": 1_000_000, "2026-10-31": 1_100_000, "2026-11-20": 1_100_000},
    "card": {"2026-09-30": 0, "2026-10-31": 0, "2026-11-20": 12_549},
    "venmo": {"2026-09-30": 0, "2026-10-31": 0, "2026-11-20": 0},
    "fid": {"2026-09-30": 50_000, "2026-10-31": 52_000, "2026-11-20": 54_000},
}


# (ticker, name, type, is_cash_equivalent)
SECURITIES = {
    "VTI": ("Total Stock Market ETF", "etf", False),
    "SPAXX": ("Government Money Market", "mutual fund", True),
}
# Fidelity positions by snapshot day: (ticker, quantity, value cents, cost basis cents).
# Nov 20: 375 + 165 = 540, the account's balance that day.
HOLDINGS = {
    "2026-10-31": (("VTI", 1.25, 36_000, 34_000), ("SPAXX", 160.0, 16_000, 16_000)),
    "2026-11-20": (("VTI", 1.25, 37_500, 34_000), ("SPAXX", 165.0, 16_500, 16_500)),
}
# Fidelity activity: (day, type, subtype, ticker, cents; + = cash out of the account)
INVESTMENT_TXNS = (
    ("2026-09-26", "cash", "contribution", None, -50_000),
    ("2026-09-27", "buy", "buy", "VTI", 34_000),
    ("2026-10-15", "cash", "dividend", "VTI", -275),
    ("2026-10-16", "buy", "buy", "SPAXX", 275),  # sweep fund: not counted as a buy
)


def _populate_investments(session: Session, fid: Account) -> None:
    secs = {}
    for ticker, (name, type_, cash) in SECURITIES.items():
        sec = Security(
            plaid_security_id=f"sec_{ticker.lower()}",
            ticker=ticker,
            name=name,
            type=type_,
            is_cash_equivalent=cash,
        )
        session.add(sec)
        session.flush()
        secs[ticker] = sec.id
    for day, rows in HOLDINGS.items():
        for ticker, qty, value, basis in rows:
            session.add(
                Holding(
                    account_id=fid.id,
                    security_id=secs[ticker],
                    date=dt.date.fromisoformat(day),
                    quantity=qty,
                    value_cents=value,
                    cost_basis_cents=basis,
                )
            )
    for n, (day, type_, subtype, traded, cents) in enumerate(INVESTMENT_TXNS, 1):
        session.add(
            InvestmentTxn(
                account_id=fid.id,
                security_id=secs[traded] if traded else None,
                plaid_investment_transaction_id=f"inv_{n:03d}",
                date=dt.date.fromisoformat(day),
                name=subtype.upper(),
                type=type_,
                subtype=subtype,
                amount_cents=cents,
            )
        )
    session.flush()


def _populate(session: Session) -> None:
    institutions: dict[str, Item] = {}
    accounts: dict[str, Account] = {}
    synced = NOW.astimezone(dt.UTC) - dt.timedelta(hours=2)
    for key, (inst_name, name, acct_type, mask) in ACCOUNTS.items():
        if inst_name not in institutions:
            slug = inst_name.lower().replace(" ", "_")
            inst = Institution(plaid_institution_id=f"ins_{slug}", name=inst_name)
            session.add(inst)
            session.flush()
            item = Item(
                institution_id=inst.id,
                plaid_item_id=f"item_{slug}",
                plaid_env="sandbox",
                last_synced_at=synced,
            )
            session.add(item)
            session.flush()
            institutions[inst_name] = item
        acct = Account(
            item_id=institutions[inst_name].id,
            plaid_account_id=f"acct_{key}",
            name=name,
            type=acct_type,
            mask=mask,
        )
        session.add(acct)
        session.flush()
        accounts[key] = acct
    for n, (key, day, cents, desc, merchant, pfc, pfc_detail, pending) in enumerate(TXNS, 1):
        session.add(
            Transaction(
                account_id=accounts[key].id,
                plaid_transaction_id=f"txn_{n:03d}",
                date=dt.date.fromisoformat(day),
                amount_cents=cents,
                raw_name=desc,
                merchant_name=merchant,
                plaid_pfc_primary=pfc,
                plaid_pfc_detailed=pfc_detail,
                pending=pending,
            )
        )
    for key, by_day in SNAPSHOTS.items():
        for day, cents in by_day.items():
            session.add(
                BalanceSnapshot(
                    account_id=accounts[key].id,
                    date=dt.date.fromisoformat(day),
                    current_cents=cents,
                )
            )
    session.flush()
    _populate_investments(session, accounts["fid"])
    apply_ledger_rules(session, categories=False)
    zone = ZoneInfo("America/Los_Angeles")
    profile.add_owner_fact(
        session,
        topic="preferences",
        subject="safety_floor",
        fact="Keep at least $14,000 across checking and savings.",
        now=NOW,
        zone=zone,
    )
    profile.add_owner_fact(
        session,
        topic="planned_expenses",
        subject="holiday_flights",
        fact="Holiday flights home, about $600.",
        now=NOW,
        zone=zone,
        event_date=dt.date(2026, 12, 20),
    )
    detect_obligations(session, NOW.date(), NOW.astimezone(dt.UTC))


def build_fixture_db(path: Path) -> str:
    """Create the fixture database at ``path`` (must not exist). Returns its URL."""
    if path.exists():
        raise FileExistsError(path)
    url = f"sqlite:///{path}"
    upgrade_to_head(url)
    engine = make_engine(url)
    try:
        with make_session_factory(engine)() as session:
            _populate(session)
            session.commit()
    finally:
        engine.dispose()
    return url
