"""Plan screen endpoints match Claude's forecast and upcoming tools (Phase 5, chunks 30-31)."""

from __future__ import annotations

import datetime as dt
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from api.app import create_app
from db.migrate import ensure_views
from db.models import Obligation
from db.session import make_engine, make_session_factory
from mcp_server.tools._common import ToolEnv, usd
from mcp_server.tools.forecast import forecast_cash
from mcp_server.tools.obligations import upcoming_obligations
from tests import factories as f

LA = ZoneInfo("America/Los_Angeles")
NOW = dt.datetime(2026, 12, 5, 9, 0, tzinfo=LA)
TODAY = NOW.date()


def _manual(s: Session, kind: str, cents: int, *, rrule: str | None, due: str, **kw: Any) -> None:
    s.add(
        Obligation(
            kind=kind,
            label=f"test {kind}",
            amount_cents=cents,
            amount_basis="owner",
            rrule=rrule,
            due_date=dt.date.fromisoformat(due),
            source="manual",
            status="active",
            schedule_by_owner=True,
            **kw,
        )
    )


@pytest.fixture
def env(migrated_url: str) -> ToolEnv:
    ensure_views(migrated_url)
    rw: sessionmaker[Session] = make_session_factory(make_engine(migrated_url))
    with rw() as s:
        chk = f.account(s, name="Checking", mask="1111")
        card = f.account(s, type="credit", name="Card", mask="2222")
        f.snapshot(s, chk, "2026-12-04", 1_000_000)
        f.snapshot(s, card, "2026-12-04", 0)
        first = TODAY - dt.timedelta(days=90)
        for n in range(9):
            f.txn(s, card, 12000, first + dt.timedelta(days=10 * n), kind="spend")
        _manual(s, "income", -300_000, rrule=None, due="2026-12-15")
        _manual(
            s,
            "rent",
            200_000,
            rrule="FREQ=MONTHLY;BYMONTHDAY=1",
            due="2027-01-01",
            merchant="Landlord\x00 LLC",
        )
        s.commit()
    return ToolEnv(make_session_factory(make_engine(migrated_url, read_only=True)), lambda: NOW)


def _client(env: ToolEnv) -> TestClient:
    return TestClient(create_app(env.session_factory, env.now), base_url="http://localhost")


def test_forecast_matches_forecast_cash(env: ToolEnv) -> None:
    api = _client(env).get("/api/forecast", params={"days": 45}).json()
    tool = forecast_cash(env, days=45)
    assert usd(api["cash_now_cents"]) == tool["cash_now_usd"]
    assert usd(api["end_cash_cents"]) == tool["end_cash_usd"]
    assert usd(api["lowest"]["cash_cents"]) == tool["lowest"]["cash_usd"]
    assert api["lowest"]["date"] == tool["lowest"]["date"]
    assert usd(api["can_spend_today_cents"]) == tool["can_spend_today_usd"]
    assert [(d["date"], usd(d["cash_cents"])) for d in api["daily_cash"]] == [
        (d["date"], d["cash_usd"]) for d in tool["daily_cash"]
    ]
    assert [(e["date"], e["what"]) for e in api["events"]] == [
        (e["date"], e["what"]) for e in tool["events"]
    ]
    assert api["assumptions"] == tool["assumptions"]
    assert api["not_counted"] == tool["not_counted"]
    assert api["purchase"] is None
    assert api["as_of"] is not None or "data_quality" in api


def test_purchase_check_matches_forecast_cash(env: ToolEnv) -> None:
    api = (
        _client(env)
        .get(
            "/api/forecast",
            params={"days": 60, "purchase_cents": 120_000, "purchase_date": "2026-12-20"},
        )
        .json()
    )
    tool = forecast_cash(env, days=60, planned_purchase_usd=1200, purchase_date="2026-12-20")
    p, t = api["purchase"], tool["purchase"]
    assert usd(p["amount_cents"]) == t["amount_usd"] and p["date"] == t["date"]
    assert p["stays_above_floor"] == t["stays_above_floor"]
    assert usd(p["room_above_floor_cents"]) == t["room_above_floor_usd"]
    assert usd(p["most_that_day_cents"]) == t["most_you_could_spend_that_day_usd"]
    assert usd(p["lowest"]["cash_cents"]) == t["lowest_with_purchase"]["cash_usd"]


def test_payee_text_is_cleaned(env: ToolEnv) -> None:
    api = _client(env).get("/api/forecast", params={"days": 60}).json()
    payees = [e["payee"] for e in api["events"] if e["payee"]]
    assert payees and all("\x00" not in p for p in payees)


@pytest.mark.parametrize(
    "params",
    [
        {"days": 0},
        {"days": 121},
        {"purchase_cents": 0},
        {"purchase_cents": -5},
        {"purchase_date": "2026-12-20"},  # date without an amount
        {"purchase_cents": 100, "purchase_date": "2026-12-01"},  # in the past
        {"purchase_cents": 100, "purchase_date": "2027-06-01", "days": 30},  # past the end
    ],
)
def test_forecast_rejects_bad_input(env: ToolEnv, params: dict[str, Any]) -> None:
    assert _client(env).get("/api/forecast", params=params).status_code == 422


def test_upcoming_matches_upcoming_obligations(env: ToolEnv) -> None:
    api = _client(env).get("/api/upcoming", params={"days": 60}).json()
    tool = upcoming_obligations(env, days=60)
    assert usd(api["money_out_cents"]) == tool["money_out_usd"]
    assert usd(api["money_in_cents"]) == tool["money_in_usd"]
    assert usd(api["net_cents"]) == tool["net_usd"]
    assert (
        usd(api["money_out_before_next_income_cents"]) == (tool["money_out_before_next_income_usd"])
    )
    assert api["next_income"]["date"] == tool["next_income"]["date"]
    assert [(i["date"], i["type"], usd(abs(i["amount_cents"]))) for i in api["items"]] == [
        (i["date"], i["type"], i["amount_usd"]) for i in tool["items"]
    ]
    assert api["note"] == tool["note"]
    assert all("\x00" not in (i["payee"] or "") for i in api["items"])


def test_card_without_due_date_says_how_to_fix_it(migrated_url: str, env: ToolEnv) -> None:
    rw: sessionmaker[Session] = make_session_factory(make_engine(migrated_url))
    with rw() as s:
        card = f.account(s, type="credit", name="New Card", mask="4444")
        f.snapshot(s, card, "2026-12-04", 25_000)
        s.commit()
        card_id = card.id
    api = _client(env).get("/api/upcoming").json()
    tool = upcoming_obligations(env)
    assert len(api["cards_without_a_due_date"]) == len(tool["cards_without_a_due_date"]) == 1
    card = api["cards_without_a_due_date"][0]
    assert card["owed_cents"] == 25_000 and card["account_id"] == card_id
    assert card["command"] == f"uv run python -m sync.cli obligations card-due {card_id} <day>"


@pytest.mark.parametrize("days", [0, 121])
def test_upcoming_rejects_bad_days(env: ToolEnv, days: int) -> None:
    assert _client(env).get("/api/upcoming", params={"days": days}).status_code == 422
