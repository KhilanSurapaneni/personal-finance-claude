"""Dashboard actions (Phase 5, chunk 37): same-origin only, narrow writer, audit-logged."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Iterator
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import DatabaseError
from sqlalchemy.orm import Session

from api.app import create_app
from db import profile
from db.models import AuditLog, ProfileFact, RulesRequest, TransferExclusion, TransferLink
from db.session import make_dashboard_engine, make_engine, make_session_factory
from tests import factories as f

LA = ZoneInfo("America/Los_Angeles")
NOW = dt.datetime(2026, 12, 7, 9, 0, tzinfo=LA)
TAILNET = "my-mac.tail1234.ts.net"
ORIGIN = f"https://{TAILNET}"
GOOD = {"Origin": ORIGIN, "X-Finance-Action": "1"}


@pytest.fixture
def writer(migrated_url: str) -> Iterator[Engine]:
    eng = make_dashboard_engine(migrated_url)
    yield eng
    eng.dispose()


@pytest.fixture
def client(migrated_url: str, writer: Engine) -> Iterator[TestClient]:
    app = create_app(
        make_session_factory(make_engine(migrated_url, read_only=True)),
        lambda: NOW,
        hosts=frozenset({TAILNET}),
        writer=make_session_factory(writer),
    )
    with TestClient(app, base_url=ORIGIN) as c:
        yield c


def pending(session: Session, subject: str = "rent") -> int:
    made = profile.propose(
        session,
        topic="fixed_costs",
        subject=subject,
        fact=f"{subject} is $1,500 a month",
        confidence="high",
        now=NOW,
        zone=LA,
    )
    session.commit()
    return made.fact.id


def post(client: TestClient, path: str, body: Any = None, **headers: str) -> Any:
    return client.post(path, json={} if body is None else body, headers=headers or GOOD)


# --- what gets through ---------------------------------------------------------------


def test_approve_and_reject_facts(client: TestClient, session: Session) -> None:
    first = pending(session)
    r = post(client, f"/api/facts/{first}/approve")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "active"
    session.expire_all()
    fact = session.get_one(ProfileFact, first)
    assert (fact.status, fact.approved_by) == ("active", "owner")

    second = pending(session, "gym")
    assert post(client, f"/api/facts/{second}/reject").json()["status"] == "rejected"
    assert post(client, f"/api/facts/{first}/reject").status_code == 200  # forget an active one
    again = post(client, f"/api/facts/{first}/reject")
    assert again.status_code == 422 and "already rejected" in again.json()["detail"]

    rows = session.scalars(select(AuditLog).order_by(AuditLog.id)).all()
    assert [(r.tool, r.caller) for r in rows] == [
        ("dashboard:approve_fact", "dashboard"),
        ("dashboard:reject_fact", "dashboard"),
        ("dashboard:reject_fact", "dashboard"),
    ]
    assert json.loads(rows[0].args_json) == {"fact_id": first}


def test_transfer_decisions(client: TestClient, session: Session) -> None:
    chk = f.account(session, name="Checking")
    sav = f.account(session, name="Savings")
    out = f.txn(session, chk, 40_000, "2026-12-01")
    inn = f.txn(session, sav, -40_000, "2026-12-02")
    session.commit()
    r = post(client, "/api/transfers/decide", {"action": "pair", "txn_ids": [out.id, inn.id]})
    assert r.status_code == 200, r.text
    link = session.scalars(select(TransferLink)).one()
    assert (link.rule, link.decided_by) == ("manual", "owner")
    assert session.scalars(select(RulesRequest.requested_by)).all() == ["owner"]

    assert (
        post(client, "/api/transfers/decide", {"action": "undo", "txn_ids": [out.id]}).status_code
        == 200
    )
    r = post(client, "/api/transfers/decide", {"action": "not_transfer", "txn_ids": [out.id]})
    assert r.status_code == 200
    session.expire_all()
    assert session.scalars(select(TransferLink)).all() == []
    assert session.scalars(select(TransferExclusion.txn_id)).all() == [out.id]
    tools = session.scalars(select(AuditLog.tool)).all()
    assert tools == ["dashboard:decide_transfer"] * 3


@pytest.mark.parametrize(
    "body",
    [
        {"action": "delete"},
        {"action": "confirm"},
        {"action": "pair", "txn_ids": [1]},
        {"action": "not_transfer", "txn_ids": ["1"]},
        {"action": "not_transfer", "txn_ids": [1, 2, 3]},
        [1, 2],
    ],
)
def test_bad_transfer_bodies_are_422(client: TestClient, body: Any) -> None:
    assert post(client, "/api/transfers/decide", body).status_code == 422


# --- what is refused ------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {"X-Finance-Action": "1"},  # no Origin
        {"Origin": "https://evil.example", "X-Finance-Action": "1"},
        {"Origin": "http://my-mac.tail1234.ts.net.evil.example", "X-Finance-Action": "1"},
        {"Origin": "null", "X-Finance-Action": "1"},
        {"Origin": ORIGIN},  # no custom header
        {"Origin": ORIGIN, "X-Finance-Action": "yes"},
    ],
)
def test_cross_site_or_headerless_posts_are_403(
    client: TestClient, session: Session, headers: dict[str, str]
) -> None:
    fact = pending(session)
    assert post(client, f"/api/facts/{fact}/approve", **headers).status_code == 403
    session.expire_all()
    assert session.get_one(ProfileFact, fact).status == "pending"


def test_a_plain_form_post_is_refused(client: TestClient, session: Session) -> None:
    fact = pending(session)
    r = client.post(
        f"/api/facts/{fact}/approve",
        data={"x": "1"},
        headers=GOOD,
    )
    assert r.status_code == 415


def test_large_bodies_are_413(client: TestClient) -> None:
    r = client.post(
        "/api/transfers/decide",
        content=json.dumps({"action": "undo", "pad": "x" * 5000}),
        headers={**GOOD, "Content-Type": "application/json"},
    )
    assert r.status_code == 413


@pytest.mark.parametrize(
    "path", ["/api/profile", "/api/facts/1/delete", "/api/obligations/1", "/api/facts/x/approve"]
)
def test_other_posts_are_405(client: TestClient, path: str) -> None:
    assert post(client, path).status_code == 405


def test_without_a_writer_every_post_is_405(migrated_url: str, session: Session) -> None:
    fact = pending(session)
    app = create_app(make_session_factory(make_engine(migrated_url, read_only=True)), lambda: NOW)
    with TestClient(app, base_url="http://localhost") as c:
        r = c.post(
            f"/api/facts/{fact}/approve",
            json={},
            headers={"Origin": "http://localhost", "X-Finance-Action": "1"},
        )
    assert r.status_code == 405


def test_reads_still_use_the_read_only_engine(client: TestClient) -> None:
    app = client.app
    factory = app.state.session_factory  # type: ignore[attr-defined]
    with factory() as s, pytest.raises(DatabaseError):
        s.execute(text("DELETE FROM audit_log"))


# --- the writer itself ----------------------------------------------------------------


def run(engine: Engine, sql: str) -> None:
    with engine.begin() as conn:
        conn.execute(text(sql))


@pytest.fixture
def seeded(session: Session) -> None:
    pending(session)
    chk = f.account(session, name="Checking")
    f.txn(session, chk, 1_000, "2026-12-01")
    session.commit()


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE profile_facts SET fact = 'x'",
        "UPDATE profile_facts SET topic = 'goals'",
        "UPDATE profile_facts SET status = 'active', approved_by = 'claude',"
        " expires_at = '2027-06-01'",
        "INSERT INTO profile_facts (topic, subject, fact, proposed_by, status, confidence,"
        " created_at, updated_at) VALUES ('goals', 'x', 'x', 'owner', 'active', 'high',"
        " '2026-12-07', '2026-12-07')",
        "DELETE FROM profile_facts",
        "UPDATE obligations SET amount_cents = 1",
        "UPDATE transactions SET kind = 'transfer'",
        "SELECT raw_name FROM transactions",
        "SELECT count(*) FROM transactions",
        "UPDATE audit_log SET tool = 'x'",
        "DELETE FROM audit_log",
        "INSERT INTO audit_log (ts, tool, args_json, duration_ms, caller, outcome,"
        " created_at, updated_at) VALUES ('2026-12-07', 'x', '{}', 1, 'stdio', 'ok',"
        " '2026-12-07', '2026-12-07')",
        "INSERT INTO rules_requests (requested_by, requested_at, created_at, updated_at)"
        " VALUES ('claude', '2026-12-07', '2026-12-07', '2026-12-07')",
        "INSERT INTO transfer_exclusions (txn_id, decided_by, decided_at, created_at,"
        " updated_at) VALUES (1, 'claude', '2026-12-07', '2026-12-07', '2026-12-07')",
        "UPDATE accounts SET display_name = 'x'",
        "DROP TRIGGER temp.dashboard_fact_update",
    ],
)
def test_dashboard_writer_refuses_anything_else(seeded: None, writer: Engine, sql: str) -> None:
    with pytest.raises(DatabaseError):
        run(writer, sql)
