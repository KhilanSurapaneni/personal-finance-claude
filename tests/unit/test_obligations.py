"""Obligations (CLAUDE.md §6.4): schedules, detection, the upcoming list, tool and CLI."""

from __future__ import annotations

import asyncio
import datetime as dt
from collections.abc import Iterator
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy import select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from db import schedule
from db import session as db_session
from db.migrate import ensure_views
from db.models import Account, Obligation, Transaction, TransferLink
from db.queries.obligations import payee_key, upcoming
from db.session import make_engine, make_session_factory
from mcp_server.server import build_server
from mcp_server.tools._common import ToolEnv
from sync import cli
from sync.obligations import detect_obligations, month_day, rhythm
from tests import factories as f

LA = ZoneInfo("America/Los_Angeles")
TODAY = dt.date(2026, 12, 4)
NOW = dt.datetime(2026, 12, 4, 9, 0, tzinfo=LA)


def d(text: str) -> dt.date:
    return dt.date.fromisoformat(text)


# --- schedules ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rule", "anchor", "expected"),
    [
        ("FREQ=MONTHLY;BYMONTHDAY=31", "2027-01-31", ["2027-02-28", "2027-03-31"]),
        ("FREQ=MONTHLY;BYMONTHDAY=-1", "2026-11-30", ["2026-12-31", "2027-01-31"]),
        ("FREQ=MONTHLY;BYMONTHDAY=28", "2026-12-03", ["2026-12-28", "2027-01-28"]),
        ("FREQ=MONTHLY;INTERVAL=6;BYMONTHDAY=15", "2026-08-15", ["2027-02-15", "2027-08-15"]),
        ("FREQ=WEEKLY;INTERVAL=2", "2026-11-20", ["2026-12-04", "2026-12-18"]),
    ],
)
def test_occurrences_after_the_anchor(rule: str, anchor: str, expected: list[str]) -> None:
    got = schedule.occurrences(schedule.parse(rule), d(anchor), d(anchor), d("2027-12-31"))
    assert [x.isoformat() for x in got[:2]] == expected


@pytest.mark.parametrize(
    "text",
    [
        "FREQ=DAILY",
        "FREQ=MONTHLY",
        "FREQ=MONTHLY;BYMONTHDAY=0",
        "FREQ=MONTHLY;BYMONTHDAY=32",
        "FREQ=WEEKLY;BYMONTHDAY=3",
        "FREQ=WEEKLY;INTERVAL=0",
        "FREQ=MONTHLY;BYMONTHDAY=1;COUNT=3",
        "FREQ=MONTHLY;FREQ=WEEKLY",
        "garbage",
    ],
)
def test_unsupported_rules_are_rejected(text: str) -> None:
    with pytest.raises(schedule.ScheduleError):
        schedule.parse(text)


def test_describe() -> None:
    assert schedule.describe(schedule.monthly(2)) == "monthly on the 2nd"
    assert schedule.describe(schedule.monthly(-1)) == "monthly on the last day"
    assert schedule.describe(schedule.weekly(2), d("2026-11-20")) == "every 2 weeks (Fridays)"


# --- detection helpers ---------------------------------------------------------------


def test_month_day() -> None:
    assert month_day([d("2026-09-30"), d("2026-10-31"), d("2026-11-30"), d("2026-12-03")]) == -1
    assert month_day([d("2026-09-07"), d("2026-10-01"), d("2026-11-02"), d("2026-12-01")]) == 1
    assert month_day([d("2026-10-02"), d("2026-11-03")]) == 3  # tie: most recent


def test_rhythm() -> None:
    biweekly = rhythm([d("2026-10-23"), d("2026-11-06"), d("2026-11-20")])
    assert biweekly is not None and str(biweekly[0]) == "FREQ=WEEKLY;INTERVAL=2"
    assert rhythm([d("2026-10-01"), d("2026-10-09"), d("2026-11-20")]) is None


def test_payee_key_drops_the_p2p_memo() -> None:
    assert payee_key(None, 'Sam Okafor "⛽ gas"') == "SAM OKAFOR"
    assert payee_key("Birch & Partners", "BIRCH PMT 123") == "BIRCH & PARTNERS"


# --- a ledger like the owner's -------------------------------------------------------


def _income(s: Session, acct: Account, cents: int, on: str, who: str, **kw: Any) -> None:
    f.txn(s, acct, -cents, on, merchant=None, raw_name=who, kind="income", **kw)


def _spend(s: Session, acct: Account, cents: int, on: str, who: str, **kw: Any) -> Transaction:
    return f.txn(s, acct, cents, on, merchant=who, kind="spend", **kw)


@pytest.fixture
def ledger(session: Session, migrated_url: str) -> dict[str, Account]:
    ensure_views(migrated_url)
    chk = f.account(session, name="Checking", mask="1111")
    sav = f.account(session, name="Savings", mask="2222", subtype="savings")
    card = f.account(session, type="credit", name="Cash Rewards", mask="3333")
    new_card = f.account(session, type="credit", name="Sapphire", mask="4242")

    for on, cents in (("2026-10-23", 205000), ("2026-11-06", 221500), ("2026-11-20", 198750)):
        _income(session, sav, cents, on, "ORBITAL WIDGETS")
    for on in ("2026-07-31", "2026-08-14", "2026-08-28"):  # old job: stopped
        _income(session, chk, 275000, on, "ACME ROBOTICS")
    for on, cents in (
        ("2026-09-07", 112500),
        ("2026-09-25", 8000),  # a one-off small transfer, not the monthly one
        ("2026-10-01", 112500),
        ("2026-11-02", 99000),
        ("2026-12-01", 120000),
    ):
        _income(session, chk, cents, on, f'JAMIE RIVERA "note {on}"')
    for on in ("2026-09-30", "2026-10-31", "2026-11-30"):
        _income(session, sav, 2900, on, "Monthly Interest Paid")  # too small to count
    for on in ("2026-10-02", "2026-11-02", "2026-12-02"):
        _spend(
            session,
            chk,
            121250,
            on,
            "Birch & Partners",
            plaid_pfc_detailed="RENT_AND_UTILITIES_RENT",
        )
    for on in ("2026-10-05", "2026-10-19", "2026-11-23"):
        _spend(session, chk, 640, on, "Coffee Shop")  # irregular
    for on in ("2026-09-14", "2026-10-14", "2026-11-14"):
        _spend(session, card, 2000, on, "Claude Sub")  # on a card: inside the card payment
    for on in ("2026-09-10", "2026-10-10", "2026-11-10"):
        out = f.txn(
            session, chk, 50000, on, merchant=None, raw_name="BOFA PAYMENT", kind="transfer"
        )
        paid = f.txn(session, card, -50000, on, merchant=None, raw_name="PAYMENT", kind="transfer")
        session.add(
            TransferLink(
                out_txn_id=out.id, in_txn_id=paid.id, rule="card_payment", confidence="high"
            )
        )
    f.snapshot(session, card, "2026-12-04", 81230)
    f.snapshot(session, new_card, "2026-12-04", 187420)
    session.commit()
    return {"checking": chk, "savings": sav, "card": card, "new_card": new_card}


def detected(session: Session) -> dict[str, Obligation]:
    return {o.detect_key or "": o for o in session.scalars(select(Obligation))}


def test_detects_paychecks_family_income_rent_and_card(
    session: Session, ledger: dict[str, Account]
) -> None:
    report = detect_obligations(session, TODAY, NOW)
    found = detected(session)
    chk, sav, card = ledger["checking"], ledger["savings"], ledger["card"]
    assert (
        sorted(report.added)
        == sorted(found)
        == sorted(
            [
                f"income:{sav.id}:ORBITAL WIDGETS",
                f"income:{chk.id}:JAMIE RIVERA",
                f"out:{chk.id}:BIRCH & PARTNERS",
                f"card:{card.id}",
            ]
        )
    )
    pay = found[f"income:{sav.id}:ORBITAL WIDGETS"]
    assert (pay.amount_cents, pay.rrule) == (-198750, "FREQ=WEEKLY;INTERVAL=2")
    family = found[f"income:{chk.id}:JAMIE RIVERA"]
    assert (family.amount_cents, family.rrule) == (-99000, "FREQ=MONTHLY;BYMONTHDAY=1")
    assert family.merchant == "JAMIE RIVERA"  # the memo isn't kept
    rent = found[f"out:{chk.id}:BIRCH & PARTNERS"]
    assert (rent.kind, rent.amount_cents, rent.rrule) == (
        "rent",
        121250,
        "FREQ=MONTHLY;BYMONTHDAY=2",
    )
    bill = found[f"card:{card.id}"]
    assert (bill.amount_cents, bill.rrule, bill.pay_from_account_id) == (
        81230,
        "FREQ=MONTHLY;BYMONTHDAY=10",
        chk.id,
    )


def test_upcoming_list_and_totals(session: Session, ledger: dict[str, Account]) -> None:
    detect_obligations(session, TODAY, NOW)
    up = upcoming(session, TODAY, 45)
    got = [(o.date.isoformat(), o.amount_cents) for o in up.occurrences]
    assert got == [
        ("2026-12-04", -198750),
        ("2026-12-10", 81230),  # only the next card payment
        ("2026-12-18", -198750),
        ("2027-01-01", -99000),
        ("2027-01-01", -198750),
        ("2027-01-02", 121250),
        ("2027-01-15", -198750),
    ]
    assert up.out_cents == 81230 + 121250 and up.in_cents == 4 * 198750 + 99000
    assert up.next_income is not None and up.next_income.date == TODAY
    ((ref, owed),) = up.unscheduled_cards
    assert ref.id == ledger["new_card"].id and owed == 187420
    assert str(ref) == "Test Bank Sapphire (••4242)"


def test_expected_income_not_seen_yet_is_late(session: Session, ledger: dict[str, Account]) -> None:
    detect_obligations(session, TODAY, NOW)
    later = TODAY + dt.timedelta(days=2)
    first = upcoming(session, later, 30).occurrences[0]
    assert first.date == TODAY and first.late


def test_owner_changes_survive_detection(session: Session, ledger: dict[str, Account]) -> None:
    detect_obligations(session, TODAY, NOW)
    found = detected(session)
    chk = ledger["checking"]
    rent = found[f"out:{chk.id}:BIRCH & PARTNERS"]
    rent.amount_cents, rent.amount_basis = 120000, "owner"
    family = found[f"income:{chk.id}:JAMIE RIVERA"]
    family.status = "off"
    session.commit()

    detect_obligations(session, TODAY, NOW)
    session.commit()
    assert (rent.amount_cents, family.status) == (120000, "off")
    assert all(o.obligation.id != family.id for o in upcoming(session, TODAY, 45).occurrences)


def test_stops_when_no_longer_seen_and_comes_back(
    session: Session, ledger: dict[str, Account]
) -> None:
    detect_obligations(session, TODAY, NOW)
    key = f"out:{ledger['checking'].id}:BIRCH & PARTNERS"
    rent_txns = session.scalars(
        select(Transaction).where(Transaction.merchant_name == "Birch & Partners")
    ).all()
    for t in rent_txns:
        t.removed_at = NOW
    report = detect_obligations(session, TODAY, NOW)
    assert report.stopped == [key] and detected(session)[key].status == "stopped"
    for t in rent_txns:
        t.removed_at = None
    detect_obligations(session, TODAY, NOW)
    assert detected(session)[key].status == "active"


# --- MCP tool ------------------------------------------------------------------------


@pytest.fixture
def env(ledger: dict[str, Account], session: Session, migrated_url: str) -> ToolEnv:
    detect_obligations(session, TODAY, NOW)
    session.commit()
    return ToolEnv(
        session_factory=make_session_factory(make_engine(migrated_url, read_only=True)),
        now=lambda: NOW,
    )


def call(env: ToolEnv, args: dict[str, Any]) -> dict[str, Any]:
    result = asyncio.run(build_server(env).call_tool("upcoming_obligations", args))
    return result.structured_content  # type: ignore[no-any-return]


def test_tool_result(env: ToolEnv) -> None:
    r = call(env, {"days": 45})
    assert (r["money_out_usd"], r["money_in_usd"], r["net_usd"]) == (2024.8, 8940.0, 6915.2)
    assert r["next_income"] == {"date": "2026-12-04", "amount_usd": 1987.5}
    rent = next(i for i in r["items"] if i["type"] == "rent")
    assert rent["untrusted_text"] == {"payee": "Birch & Partners"}
    assert "Birch" not in str({k: v for k, v in rent.items() if k != "untrusted_text"})
    card = next(i for i in r["items"] if i["type"] == "card payment")
    assert card["paid_from"] == "Test Bank Checking (••1111)" and "untrusted_text" not in card
    (unknown,) = r["cards_without_a_due_date"]
    assert unknown["owed_usd"] == 1874.2
    assert "as_of" in r and "data_quality" in r


@pytest.mark.parametrize("days", [0, 121])
def test_tool_rejects_bad_days(env: ToolEnv, days: int) -> None:
    with pytest.raises(ToolError, match="days must be"):
        call(env, {"days": days})


# --- owner CLI -----------------------------------------------------------------------


@pytest.fixture
def cli_db(
    ledger: dict[str, Account], migrated_url: str, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    monkeypatch.setenv("DATABASE_URL", migrated_url)
    db_session.get_engine.cache_clear()
    monkeypatch.setattr(cli, "now_local", lambda: NOW)
    yield
    db_session.get_engine.cache_clear()


def ob(*args: str) -> Any:
    return CliRunner().invoke(cli.app, ["obligations", *args])


def test_cli_detect_card_due_add_set_off(
    cli_db: None, ledger: dict[str, Account], session: Session
) -> None:
    assert "4 new" in ob("detect").output
    new_card, chk = ledger["new_card"], ledger["checking"]
    out = ob("upcoming").output
    assert "payment date unknown" in out and f"card-due {new_card.id}" in out

    due = ob("card-due", str(new_card.id), "15", "--pay-from", str(chk.id))
    assert due.exit_code == 0, due.output
    assert "monthly on the 15th, currently $1,874.20 owed" in due.output
    added = ob("add", "tuition", "Spring tuition", "3850", "--on", "2027-01-10")
    assert added.exit_code == 0, added.output
    out = ob("upcoming").output
    assert "payment date unknown" not in out
    assert "2026-12-15   -$1,874.20" in out and "2027-01-10   -$3,850.00  Spring tuition" in out

    rent_id = next(o.id for o in session.scalars(select(Obligation)) if o.kind == "rent")
    assert ob("set", str(rent_id), "--amount", "1200", "--label", "Rent").exit_code == 0
    assert ob("off", str(rent_id)).exit_code == 0
    assert ob("detect").exit_code == 0  # doesn't undo either change
    session.expire_all()
    rent = session.get_one(Obligation, rent_id)
    assert (rent.amount_cents, rent.label, rent.status) == (120000, "Rent", "off")
    assert "Rent" not in ob("list").output and "Rent" in ob("list", "--all").output


@pytest.mark.parametrize(
    "args",
    [
        ["add", "groceries", "Food", "100", "--on", "2027-01-01"],
        ["add", "bill", "Gym", "0", "--day", "1"],
        ["add", "bill", "Gym", "40", "--day", "40"],
        ["add", "income", "Pay", "100", "--every-weeks", "2"],  # needs --on
        ["card-due", "1", "15"],  # a checking account, not a card
        ["set", "999", "--amount", "5"],
    ],
)
def test_cli_rejects_bad_input(cli_db: None, args: list[str]) -> None:
    assert ob(*args).exit_code != 0
