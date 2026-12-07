"""forecast_cash (CLAUDE.md §6.4, §8.2): the arithmetic, its caution, the tool and CLI."""

from __future__ import annotations

import asyncio
import datetime as dt
from collections.abc import Iterator
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from db import profile
from db import session as db_session
from db.migrate import ensure_views
from db.models import Account, Obligation
from db.queries.forecast import dollars_in, forecast
from db.session import make_engine, make_session_factory
from mcp_server.server import build_server
from mcp_server.tools._common import ToolEnv
from sync import cli
from tests import factories as f

LA = ZoneInfo("America/Los_Angeles")
NOW = dt.datetime(2026, 12, 5, 9, 0, tzinfo=LA)
TODAY = NOW.date()


@pytest.mark.parametrize(
    ("text", "cents"),
    [
        ("Keep at least $2,000 in checking.", 200000),
        ("Japan trip, about $1,200.50", 120050),
        ("Floor is $ 500", 50000),
        ("Keep 2000 dollars", None),
        ("", None),
    ],
)
def test_dollars_in(text: str, cents: int | None) -> None:
    assert dollars_in(text) == cents


def manual(session: Session, kind: str, cents: int, *, rrule: str | None, due: str) -> Obligation:
    ob = Obligation(
        kind=kind,
        label=f"test {kind}",
        amount_cents=cents,
        amount_basis="owner",
        rrule=rrule,
        due_date=dt.date.fromisoformat(due),
        source="manual",
        status="active",
        schedule_by_owner=True,
    )
    session.add(ob)
    session.flush()
    return ob


@pytest.fixture
def base(session: Session, migrated_url: str) -> dict[str, Account]:
    """$10,000 cash; $900 of card spending over exactly 90 days → $10/day."""
    ensure_views(migrated_url)
    chk = f.account(session, name="Checking", mask="1111")
    card = f.account(session, type="credit", name="Card", mask="2222")
    f.snapshot(session, chk, "2026-12-04", 1_000_000)
    f.snapshot(session, card, "2026-12-04", 0)
    first = TODAY - dt.timedelta(days=90)  # Sep 6: history starts; window = 90 days
    for n in range(9):
        f.txn(session, card, 12000, first + dt.timedelta(days=10 * n), kind="spend")
    f.txn(session, card, -18000, "2026-11-01", merchant="Store", kind="refund")  # nets
    f.txn(session, card, 5000, "2026-12-03", kind="spend", pending=True)  # not yet posted
    manual(session, "income", -300_000, rrule=None, due="2026-12-15")
    manual(session, "rent", 200_000, rrule="FREQ=MONTHLY;BYMONTHDAY=1", due="2027-01-01")
    session.commit()
    return {"checking": chk, "card": card}


def test_projection(session: Session, base: dict[str, Account]) -> None:
    fc = forecast(session, NOW, 30, purchase_cents=50_000, purchase_date=dt.date(2026, 12, 10))
    assert fc.cash_now_cents == 1_000_000
    assert (fc.spending.per_day_cents, fc.spending.window_days) == (1000, 90)
    assert [(e.date.isoformat(), e.amount_cents) for e in fc.events] == [
        ("2026-12-15", -300_000),
        ("2027-01-01", 200_000),
    ]
    # Dec 14 = 9 days of $10 before the $3,000 arrives.
    assert fc.lowest == (dt.date(2026, 12, 14), 991_000)
    # Jan 4 = 10,000 - 30 * 10 + 3,000 - 2,000
    assert fc.series[-1] == (dt.date(2027, 1, 4), 1_070_000)
    assert fc.lowest_with_purchase() == (dt.date(2026, 12, 14), 941_000)
    assert fc.floor_cents == 0 and fc.spendable_on(TODAY) == 991_000


def test_only_approved_facts_count(session: Session, base: dict[str, Account]) -> None:
    profile.propose(
        session,
        topic="preferences",
        subject="safety_floor",
        fact="Keep at least $50,000.",
        confidence="high",
        now=NOW,
        zone=LA,
    )
    profile.propose(
        session,
        topic="planned_expenses",
        subject="trip",
        fact="Trip, $5,000",
        confidence="high",
        now=NOW,
        zone=LA,
        event_date=dt.date(2026, 12, 20),
    )
    pending = forecast(session, NOW, 30)
    assert pending.floor_cents == 0 and len(pending.events) == 2  # pending: ignored

    floor = profile.add_owner_fact(
        session,
        topic="preferences",
        subject="safety_floor",
        fact="Keep at least $9,000 across my accounts.",
        now=NOW,
        zone=LA,
    )
    profile.add_owner_fact(
        session,
        topic="planned_expenses",
        subject="gift",
        fact="Birthday gift, $250",
        now=NOW,
        zone=LA,
        event_date=dt.date(2026, 12, 12),
    )
    profile.add_owner_fact(
        session,
        topic="planned_expenses",
        subject="concert",
        fact="Concert tickets sometime soon",
        now=NOW,
        zone=LA,
        event_date=dt.date(2026, 12, 13),
    )
    fc = forecast(session, NOW, 30)
    assert fc.floor_cents == 900_000 and f"#{floor.id}" in fc.floor_source
    assert (dt.date(2026, 12, 12), 25_000) in [(e.date, e.amount_cents) for e in fc.events]
    assert any("no dollar amount" in n for n in fc.not_counted)
    assert fc.spendable_on(TODAY) == 991_000 - 25_000 - 900_000
    assert forecast(session, NOW, 30, floor_cents=0).floor_cents == 0  # asked explicitly


def test_cautious_about_late_and_unknown(session: Session, base: dict[str, Account]) -> None:
    for kind, cents, rrule, last in (
        ("income", -150_000, "FREQ=WEEKLY;INTERVAL=2", "2026-11-20"),  # due Dec 4: late
        ("bill", 8_000, "FREQ=MONTHLY;BYMONTHDAY=3", "2026-11-03"),  # due Dec 3: late
    ):
        session.add(
            Obligation(
                kind=kind,
                amount_cents=cents,
                amount_basis="owner",
                rrule=rrule,
                last_seen=dt.date.fromisoformat(last),
                source="recurring_detect",
                detect_key=f"test:{kind}",
                status="active",
            )
        )
    f.snapshot(session, base["card"], "2026-12-05", 40_000)  # owed, no due date known
    fc = forecast(session, NOW, 30)
    today_events = sorted(e.amount_cents for e in fc.events if e.date == TODAY)
    assert today_events == [8_000, 40_000]  # late bill and unknown card: today
    assert all(e.amount_cents != -150_000 or e.date > TODAY for e in fc.events)
    assert any("hasn't arrived" in n for n in fc.not_counted)


def test_says_when_no_income_is_counted(session: Session, base: dict[str, Account]) -> None:
    def notes(days: int) -> list[str]:
        return forecast(session, NOW, days).not_counted

    assert not any("income" in n for n in notes(30))  # payday Dec 15 is in the window
    assert any("no income is expected by 2026-12-12" in n for n in notes(7))
    income = session.scalars(select(Obligation).where(Obligation.kind == "income")).one()
    income.status = "off"
    session.flush()
    assert any("no expected income is on file" in n for n in notes(30))
    session.execute(update(Obligation).values(status="off"))
    assert any("no bills, rent, card payments or income" in n for n in notes(30))


def test_spending_skips_bills_already_listed(session: Session, base: dict[str, Account]) -> None:
    chk = base["checking"]
    for on in ("2026-10-01", "2026-11-01", "2026-12-01"):
        f.txn(session, chk, 150_000, on, merchant="Landlord", kind="spend")
    before = forecast(session, NOW, 30).spending.per_day_cents
    session.add(
        Obligation(
            kind="rent",
            amount_cents=150_000,
            amount_basis="highest_recent",
            rrule="FREQ=MONTHLY;BYMONTHDAY=1",
            last_seen=dt.date(2026, 12, 1),
            source="recurring_detect",
            detect_key=f"out:{chk.id}:LANDLORD",
            status="active",
        )
    )
    assert before == 1000 + 5000  # $4,500 of rent over 90 days counted as everyday
    assert forecast(session, NOW, 30).spending.per_day_cents == 1000


# --- tool and CLI --------------------------------------------------------------------


@pytest.fixture
def env(base: dict[str, Account], migrated_url: str) -> ToolEnv:
    return ToolEnv(
        session_factory=make_session_factory(make_engine(migrated_url, read_only=True)),
        now=lambda: NOW,
    )


def call(env: ToolEnv, args: dict[str, Any]) -> dict[str, Any]:
    return asyncio.run(build_server(env).call_tool("forecast_cash", args)).structured_content  # type: ignore[no-any-return]


def test_tool(env: ToolEnv) -> None:
    r = call(env, {"days": 30, "planned_purchase_usd": 9500, "safety_floor_usd": 500})
    assert r["lowest"] == {"date": "2026-12-14", "cash_usd": 9910.0}
    assert r["safety_floor"] == {"usd": 500.0, "source": "given in the question"}
    assert r["purchase"]["stays_above_floor"] is False
    assert r["purchase"]["room_above_floor_usd"] == -90.0
    assert r["purchase"]["most_you_could_spend_that_day_usd"] == 9410.0
    assert len(r["daily_cash"]) == 31 and r["assumptions"]
    assert "as_of" in r and "data_quality" in r


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ({"days": 0}, "days must be"),
        ({"days": 121}, "days must be"),
        ({"planned_purchase_usd": -5}, "can't be negative"),
        ({"planned_purchase_usd": 0}, "more than 0"),
        ({"purchase_date": "2026-12-10"}, "needs planned_purchase_usd"),
        ({"planned_purchase_usd": 5, "purchase_date": "2026-12-01"}, "between today"),
        ({"planned_purchase_usd": 5, "purchase_date": "2027-03-01"}, "between today"),
    ],
)
def test_tool_input_errors(env: ToolEnv, args: dict[str, Any], message: str) -> None:
    with pytest.raises(ToolError, match=message):
        call(env, args)


@pytest.fixture
def cli_db(
    base: dict[str, Account], migrated_url: str, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    monkeypatch.setenv("DATABASE_URL", migrated_url)
    db_session.get_engine.cache_clear()
    monkeypatch.setattr(cli, "now_local", lambda: NOW)
    yield
    db_session.get_engine.cache_clear()


def test_cli(cli_db: None) -> None:
    yes = CliRunner().invoke(cli.app, ["forecast", "--days", "30", "--buy", "500"])
    assert yes.exit_code == 0, yes.output
    assert "Lowest: $9,910.00 on 2026-12-14" in yes.output and "YES: $500.00" in yes.output
    no = CliRunner().invoke(cli.app, ["forecast", "--days", "30", "--buy", "10000"])
    assert "NO: $10,000.00" in no.output
    bad = CliRunner().invoke(cli.app, ["forecast", "--on", "2026-12-10"])
    assert bad.exit_code != 0
