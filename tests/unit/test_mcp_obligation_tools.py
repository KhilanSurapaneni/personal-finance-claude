"""Claude's obligation tools (Phase 5, chunk 33): owner's request only, edits survive detection."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
from collections.abc import Iterator
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from db.migrate import ensure_views
from db.models import Account, AuditLog, Obligation
from db.session import make_audit_engine, make_engine, make_profile_engine, make_session_factory
from mcp_server.audit import AuditSink
from mcp_server.server import build_server
from mcp_server.tools._common import ToolEnv
from sync.obligations import detect_obligations
from tests import factories as f

LA = ZoneInfo("America/Los_Angeles")
NOW = dt.datetime(2026, 12, 5, 9, 0, tzinfo=LA)
TODAY = NOW.date()
ASKED = "rent went up to $1,650, it's due on the 3rd now"


@pytest.fixture
def ledger(session: Session, migrated_url: str) -> dict[str, Account]:
    ensure_views(migrated_url)
    chk = f.account(session, name="Checking", mask="1111")
    card = f.account(session, type="credit", name="New Card", mask="4444")
    for on in ("2026-09-01", "2026-10-01", "2026-11-01"):
        f.txn(
            session,
            chk,
            150_000,
            on,
            merchant="Maple Property Mgmt",
            kind="spend",
            plaid_pfc_detailed="RENT_AND_UTILITIES_RENT",
        )
    f.snapshot(session, chk, "2026-12-04", 900_000)
    f.snapshot(session, card, "2026-12-04", 12_500)
    session.commit()
    detect_obligations(session, TODAY, NOW)
    session.commit()
    return {"checking": chk, "card": card}


@pytest.fixture
def writer(migrated_url: str) -> Iterator[Engine]:
    eng = make_profile_engine(migrated_url)
    yield eng
    eng.dispose()


@pytest.fixture
def env(migrated_url: str, writer: Engine, ledger: dict[str, Account]) -> ToolEnv:
    return ToolEnv(
        session_factory=make_session_factory(make_engine(migrated_url, read_only=True)),
        now=lambda: NOW,
        audit=AuditSink(make_session_factory(make_audit_engine(migrated_url))),
        profile_writer=make_session_factory(writer),
    )


def call(server: Any, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    return asyncio.run(server.call_tool(name, args or {})).structured_content  # type: ignore[no-any-return]


def _rent_id(server: Any) -> int:
    items = call(server, "upcoming_obligations", {"days": 60})["items"]
    return next(i["obligation_id"] for i in items if i["type"] == "rent")


def test_correct_rent_shows_at_once_and_survives_detection(env: ToolEnv, session: Session) -> None:
    server = build_server(env)
    rent_id = _rent_id(server)
    done = call(
        server,
        "set_obligation",
        {"obligation_id": rent_id, "owner_request": ASKED, "amount_usd": 1650, "day_of_month": 3},
    )
    assert done["obligation"]["amount_usd"] == 1650.0
    assert done["obligation"]["amount_set_by_owner"] is True
    assert done["owner_request"] == ASKED
    rent = next(
        i
        for i in call(server, "upcoming_obligations", {"days": 60})["items"]
        if i["type"] == "rent"
    )
    assert (rent["amount_usd"], rent["date"]) == (1650.0, "2026-12-03")

    detect_obligations(session, TODAY, NOW)  # the next sync
    session.commit()
    again = next(
        i
        for i in call(server, "upcoming_obligations", {"days": 60})["items"]
        if i["type"] == "rent"
    )
    assert (again["amount_usd"], again["date"]) == (1650.0, "2026-12-03")


def test_card_due_day_moves_the_card_into_the_list(
    env: ToolEnv, ledger: dict[str, Account]
) -> None:
    server = build_server(env)
    before = call(server, "upcoming_obligations")
    card = before["cards_without_a_due_date"][0]
    assert card["account_id"] == ledger["card"].id and "set_card_due_day" in card["note"]
    call(
        server,
        "set_card_due_day",
        {
            "account_id": card["account_id"],
            "day_of_month": 12,
            "owner_request": "my new card is due on the 12th",
            "pay_from_account_id": ledger["checking"].id,
        },
    )
    after = call(server, "upcoming_obligations")
    assert after["cards_without_a_due_date"] == []
    paid = next(i for i in after["items"] if i["type"] == "card payment")
    assert (paid["date"], paid["amount_usd"]) == ("2026-12-12", 125.0)


def test_add_pause_resume_income(env: ToolEnv) -> None:
    server = build_server(env)
    added = call(
        server,
        "add_obligation",
        {
            "kind": "income",
            "label": "New job",
            "amount_usd": 4000,
            "date": "2026-12-11",
            "every_weeks": 2,
            "owner_request": "I start a new job paying $4,000 every two weeks from Dec 11",
        },
    )
    ob_id = added["obligation"]["obligation_id"]
    assert added["obligation"]["direction"] == "in"
    up = call(server, "upcoming_obligations", {"days": 30})
    assert up["next_income"] == {"date": "2026-12-11", "amount_usd": 4000.0}
    forecast = call(server, "forecast_cash", {"days": 30})
    assert any(e["what"] == "New job" for e in forecast["events"])

    call(
        server,
        "pause_obligation",
        {"obligation_id": ob_id, "owner_request": "that job fell through"},
    )
    assert call(server, "upcoming_obligations", {"days": 30})["next_income"] is None
    call(server, "resume_obligation", {"obligation_id": ob_id, "owner_request": "it's back on"})
    assert call(server, "upcoming_obligations", {"days": 30})["next_income"] is not None


@pytest.mark.parametrize(
    ("name", "args", "message"),
    [
        (
            "set_obligation",
            {"obligation_id": 1, "owner_request": " ", "amount_usd": 5},
            "owner_request",
        ),
        (
            "set_obligation",
            {"obligation_id": 999, "owner_request": "x", "amount_usd": 5},
            "no obligation",
        ),
        (
            "set_obligation",
            {"obligation_id": 1, "owner_request": "x", "amount_usd": -5},
            "negative",
        ),
        ("set_obligation", {"obligation_id": 1, "owner_request": "x"}, "nothing to change"),
        ("set_obligation", {"obligation_id": 1, "owner_request": "x", "day_of_month": 40}, "day"),
        (
            "add_obligation",
            {
                "kind": "card_statement",
                "label": "x",
                "amount_usd": 5,
                "owner_request": "x",
                "date": "2026-12-20",
            },
            "kind must be",
        ),
        (
            "set_card_due_day",
            {"account_id": 1, "day_of_month": 5, "owner_request": "x"},
            "credit card",
        ),
    ],
)
def test_bad_requests_are_refused(
    env: ToolEnv, name: str, args: dict[str, Any], message: str
) -> None:
    with pytest.raises(ToolError, match=message):
        call(build_server(env), name, args)


def test_every_edit_is_audited_with_the_owners_words(env: ToolEnv, session: Session) -> None:
    server = build_server(env)
    rent_id = _rent_id(server)
    call(
        server,
        "set_obligation",
        {"obligation_id": rent_id, "owner_request": ASKED, "amount_usd": 1650},
    )
    row = session.scalars(select(AuditLog).where(AuditLog.tool == "set_obligation")).one()
    assert json.loads(row.args_json)["owner_request"] == ASKED


def test_tools_only_change_obligations(env: ToolEnv, session: Session) -> None:
    before = {o.id: (o.kind, o.source, o.merchant) for o in session.scalars(select(Obligation))}
    server = build_server(env)
    call(
        server,
        "set_obligation",
        {"obligation_id": _rent_id(server), "owner_request": ASKED, "label": "Rent"},
    )
    session.expire_all()
    after = {o.id: (o.kind, o.source, o.merchant) for o in session.scalars(select(Obligation))}
    assert after == before  # kind, source and the third-party payee never change
