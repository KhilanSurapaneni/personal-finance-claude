"""Profile memory (CLAUDE.md §7.4, §8.4): Claude proposes; owner or Claude-on-request approves."""

from __future__ import annotations

import asyncio
import datetime as dt
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import DatabaseError
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from db import profile
from db import session as db_session
from db.migrate import ensure_views
from db.models import AuditLog, ProfileFact
from db.session import make_audit_engine, make_engine, make_profile_engine, make_session_factory
from mcp_server.audit import AuditSink
from mcp_server.server import build_server
from mcp_server.tools._common import ToolEnv
from sync import cli

LA = ZoneInfo("America/Los_Angeles")
NOW = dt.datetime(2026, 12, 4, 10, 0, tzinfo=LA)
TODAY = NOW.date()


def propose(session: Session, **kw: Any) -> ProfileFact:
    args: dict[str, Any] = {
        "topic": "fixed_costs",
        "subject": "rent",
        "fact": "Rent is $1,850 on the 1st.",
        "confidence": "high",
        "now": NOW,
        "zone": LA,
    } | kw
    return profile.propose(session, **args).fact


# --- the restricted connection Claude writes through -------------------------------


@pytest.fixture
def writer(migrated_url: str) -> Iterator[Engine]:
    eng = make_profile_engine(migrated_url)
    yield eng
    eng.dispose()


INSERT = (
    "INSERT INTO profile_facts (topic, subject, fact, proposed_by, status, confidence, "
    "created_at, updated_at) VALUES ('goals', 'house', 'Save for a house', :by, :status, "
    "'high', '2026-12-04', '2026-12-04')"
)


def run(engine: Engine, sql: str, **params: Any) -> None:
    with engine.begin() as conn:
        conn.execute(text(sql), params)


def test_claude_can_insert_a_pending_fact_and_reject_it(writer: Engine) -> None:
    run(writer, INSERT, by="claude", status="pending")
    run(writer, "UPDATE profile_facts SET status = 'rejected', decided_at = '2026-12-04'")


@pytest.mark.parametrize(
    "sql",
    [
        INSERT.replace(":by", "'claude'").replace(":status", "'active'"),
        INSERT.replace(":by", "'owner'").replace(":status", "'pending'"),
        "UPDATE profile_facts SET status = 'active'",
        "UPDATE profile_facts SET fact = 'Rent is $1'",
        "UPDATE profile_facts SET expires_at = '2099-01-01'",
        "DELETE FROM profile_facts",
        "SELECT COUNT(*) FROM transactions",
        "INSERT INTO alerts (type, key, payload_json, created_at, updated_at) "
        "VALUES ('reconcile_drift', 'x', '{}', '2026-12-04', '2026-12-04')",
        "UPDATE accounts SET display_name = 'x'",
        "DROP TRIGGER temp.claude_insert_pending_only",
        "DROP TABLE profile_facts",
    ],
)
def test_claude_cannot_do_anything_else(writer: Engine, engine: Engine, sql: str) -> None:
    run(engine, INSERT, by="owner", status="active")  # one approved fact to aim at
    with pytest.raises(DatabaseError):
        run(writer, sql)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT status, fact FROM profile_facts")).all() == [
            ("active", "Save for a house")
        ]


PENDING_WITH_EXPIRY = INSERT.replace(
    "created_at, updated_at)", "expires_at, created_at, updated_at)"
).replace("'high', '2026-12-04'", "'high', '2027-01-01', '2026-12-04'")


def test_claude_can_approve_marked_as_claude(writer: Engine, engine: Engine) -> None:
    run(writer, INSERT, by="claude", status="pending")
    run(
        writer,
        "UPDATE profile_facts SET status = 'active', approved_by = 'claude', "
        "decided_at = '2026-12-04', expires_at = '2027-06-02', fact = 'Save $20k for a house'",
    )
    with engine.connect() as conn:
        assert conn.execute(text("SELECT status, approved_by FROM profile_facts")).one() == (
            "active",
            "claude",
        )


def test_claude_can_supersede_when_approving(writer: Engine, engine: Engine) -> None:
    run(engine, INSERT, by="owner", status="active")
    run(engine, "UPDATE profile_facts SET approved_by = 'owner'")
    run(writer, "UPDATE profile_facts SET status = 'superseded', superseded_by = id")
    with engine.connect() as conn:
        assert conn.execute(text("SELECT status, approved_by FROM profile_facts")).one() == (
            "superseded",
            "owner",
        )


@pytest.mark.parametrize(
    ("setup", "sql"),
    [
        # approving must be marked as Claude's, never the owner's or unmarked
        ("pending", "UPDATE profile_facts SET status = 'active', expires_at = '2027-06-02'"),
        (
            "pending",
            "UPDATE profile_facts SET status = 'active', approved_by = 'owner', "
            "expires_at = '2027-06-02'",
        ),
        # an approval can't set an expiry the proposal didn't have... or lose one
        ("pending", "UPDATE profile_facts SET status = 'active', approved_by = 'claude'"),
        (
            "pending_expiry",
            "UPDATE profile_facts SET status = 'active', approved_by = 'claude', "
            "expires_at = '2099-01-01'",
        ),
        # can't change what a fact is about, or who proposed it
        ("pending", "UPDATE profile_facts SET topic = 'income'"),
        ("pending", "UPDATE profile_facts SET subject = 'paycheck'"),
        ("pending", "UPDATE profile_facts SET proposed_by = 'owner'"),
        ("pending", "UPDATE profile_facts SET confidence = 'low'"),
        # can't claim an insert is already approved
        (
            "none",
            INSERT.replace("status,", "status, approved_by,").replace(
                ":status,", ":status, 'claude',"
            ),
        ),
        # an approved fact: no relabeling, rewording in place or extending
        ("active", "UPDATE profile_facts SET approved_by = 'claude'"),
        ("active", "UPDATE profile_facts SET fact = 'Save $1M'"),
        ("active", "UPDATE profile_facts SET expires_at = '2099-01-01'"),
        ("active", "UPDATE profile_facts SET status = 'superseded'"),  # needs a replacement
        # rejected and superseded facts never come back
        (
            "rejected",
            "UPDATE profile_facts SET status = 'active', approved_by = 'claude', "
            "expires_at = '2027-06-02'",
        ),
        (
            "superseded",
            "UPDATE profile_facts SET status = 'active', approved_by = 'claude', "
            "expires_at = '2027-06-02'",
        ),
    ],
)
def test_claude_approval_limits(writer: Engine, engine: Engine, setup: str, sql: str) -> None:
    if setup == "pending":
        run(engine, INSERT, by="claude", status="pending")
    elif setup == "pending_expiry":
        run(engine, PENDING_WITH_EXPIRY, by="claude", status="pending")
    elif setup != "none":
        run(engine, INSERT, by="owner", status=setup)
        run(engine, "UPDATE profile_facts SET approved_by = 'owner', expires_at = '2027-01-01'")
    with engine.connect() as conn:
        before = conn.execute(text("SELECT * FROM profile_facts")).all()
    with pytest.raises(DatabaseError):
        run(writer, sql, by="claude", status="pending")
    with engine.connect() as conn:
        assert conn.execute(text("SELECT * FROM profile_facts")).all() == before


def test_rejected_facts_stay_rejected(writer: Engine, engine: Engine) -> None:
    run(engine, INSERT, by="owner", status="superseded")
    with pytest.raises(DatabaseError):
        run(writer, "UPDATE profile_facts SET status = 'rejected'")


def test_owner_connection_is_not_restricted(engine: Engine, writer: Engine) -> None:
    with writer.connect():
        pass  # the guards are TEMP: they never reach other connections
    run(engine, INSERT, by="owner", status="active")


# --- lifecycle ---------------------------------------------------------------------


def test_approve_sets_default_expiry_and_supersedes(session: Session) -> None:
    old = propose(session, fact="Rent is $1,700.")
    profile.approve(session, old.id, NOW)
    new = propose(session)
    assert profile.active_facts(session, NOW) == [old]  # pending isn't used
    replaced = profile.approve(session, new.id, NOW)
    assert replaced == [old] and old.status == "superseded" and old.superseded_by == new.id
    assert profile.active_facts(session, NOW) == [new]
    assert new.expires_at == NOW + profile.DEFAULT_LIFETIME


def test_planned_expense_expires_a_week_after_its_date(session: Session) -> None:
    trip = propose(
        session,
        topic="planned_expenses",
        subject="Japan Trip",
        fact="Japan trip, about $1,200",
        event_date=dt.date(2027, 3, 15),
    )
    assert trip.subject == "japan_trip"
    profile.approve(session, trip.id, NOW)
    assert trip.expires_at == dt.datetime(2027, 3, 23, tzinfo=LA)
    assert profile.active_facts(session, dt.datetime(2027, 3, 22, 23, tzinfo=LA)) == [trip]
    assert profile.active_facts(session, dt.datetime(2027, 3, 23, 0, 1, tzinfo=LA)) == []


def test_expired_facts_are_not_used_until_renewed(session: Session) -> None:
    fact = propose(session)
    profile.approve(session, fact.id, NOW)
    later = NOW + profile.DEFAULT_LIFETIME + dt.timedelta(days=1)
    assert profile.active_facts(session, later) == []
    profile.renew(session, fact.id, later, days=30)
    assert profile.active_facts(session, later) == [fact]


def test_identical_proposals_are_deduped(session: Session) -> None:
    first = profile.propose(
        session, topic="goals", subject="house", fact="Save  for a​ house", **_kw()
    )
    again = profile.propose(
        session, topic="goals", subject="house", fact="Save for a house", **_kw()
    )
    assert first.created and not again.created and again.fact.id == first.fact.id


def _kw() -> dict[str, Any]:
    return {"confidence": "medium", "now": NOW, "zone": LA}


def test_pending_queue_is_capped(session: Session) -> None:
    for n in range(profile.MAX_PENDING):
        propose(session, subject=f"bill_{n}")
    with pytest.raises(profile.FactError, match="already waiting"):
        propose(session, subject="one_more")


@pytest.mark.parametrize(
    ("kw", "message"),
    [
        ({"topic": "secrets"}, "topic must be"),
        ({"confidence": "certain"}, "confidence must be"),
        ({"subject": "rent; drop table"}, "subject must be"),
        ({"fact": "  \x00 "}, "empty"),
        ({"fact": "x" * 501}, "longer than"),
        ({"topic": "planned_expenses"}, "event_date"),
        ({"expires_on": TODAY}, "future"),
    ],
)
def test_bad_input_is_refused(session: Session, kw: dict[str, Any], message: str) -> None:
    with pytest.raises(profile.FactError, match=message):
        propose(session, **kw)


def test_only_pending_facts_can_be_approved(session: Session) -> None:
    fact = propose(session)
    profile.reject(session, fact.id, NOW)
    with pytest.raises(profile.FactError, match="not pending"):
        profile.approve(session, fact.id, NOW)
    with pytest.raises(profile.FactError, match="already rejected"):
        profile.reject(session, fact.id, NOW)


# --- MCP tools ---------------------------------------------------------------------


@pytest.fixture
def env(migrated_url: str, writer: Engine) -> ToolEnv:
    ensure_views(migrated_url)
    return ToolEnv(
        session_factory=make_session_factory(make_engine(migrated_url, read_only=True)),
        now=lambda: NOW,
        audit=AuditSink(make_session_factory(make_audit_engine(migrated_url))),
        profile_writer=make_session_factory(writer),
    )


def call(server: Any, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    return asyncio.run(server.call_tool(name, args or {})).structured_content  # type: ignore[no-any-return]


def test_remember_is_pending_until_the_owner_approves(env: ToolEnv, session: Session) -> None:
    server = build_server(env)
    saved = call(
        server,
        "remember_fact",
        {
            "topic": "preferences",
            "subject": "safety_floor",
            "fact": "Keep at least $2,000 in checking.",
            "confidence": "high",
        },
    )
    assert saved["status"] == "pending" and "facts review" in saved["note"]
    before = call(server, "get_profile")
    assert before["facts"] == [] and before["pending_review"] == 1
    assert "as_of" in before and "data_quality" in before

    profile.approve(session, saved["id"], NOW)
    session.commit()
    (fact,) = call(server, "get_profile")["facts"]
    assert fact["subject"] == "safety_floor" and fact["expires_on"] == "2027-06-02"

    forgotten = call(server, "forget_fact", {"fact_id": saved["id"]})
    assert forgotten["status"] == "rejected"
    assert call(server, "get_profile")["facts"] == []

    calls = [r.tool for r in session.scalars(select(AuditLog).order_by(AuditLog.id))]
    assert calls.count("remember_fact") == 1 and calls.count("forget_fact") == 1


def test_bad_tool_input_is_a_clean_error(env: ToolEnv) -> None:
    server = build_server(env)
    with pytest.raises(ToolError, match="planned_expenses need event_date"):
        call(
            server,
            "remember_fact",
            {"topic": "planned_expenses", "subject": "trip", "fact": "Trip", "confidence": "low"},
        )
    with pytest.raises(ToolError, match="no fact 99"):
        call(server, "forget_fact", {"fact_id": 99})
    with pytest.raises(ToolError, match="topic must be"):
        call(server, "get_profile", {"topic": "everything"})


def test_only_the_memory_tools_can_write(env: ToolEnv) -> None:
    tools = asyncio.run(build_server(env).list_tools())
    writes = {t.name for t in tools if not (t.annotations and t.annotations.read_only_hint)}
    assert writes == {
        "remember_fact",
        "forget_fact",
        "approve_fact",
        "reword_fact",
        "set_obligation",
        "add_obligation",
        "pause_obligation",
        "resume_obligation",
        "set_card_due_day",
        "decide_transfer",
    }


def test_without_a_writer_only_get_profile_is_offered(env: ToolEnv) -> None:
    server = build_server(
        ToolEnv(session_factory=env.session_factory, now=env.now, profile_writer=None)
    )
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert "get_profile" in names
    assert not names & {"remember_fact", "forget_fact", "approve_fact", "reword_fact"}
    assert not names & {"set_obligation", "add_obligation", "set_card_due_day", "decide_transfer"}


# --- owner CLI ---------------------------------------------------------------------


@pytest.fixture
def cli_db(migrated_url: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("DATABASE_URL", migrated_url)
    db_session.get_engine.cache_clear()
    monkeypatch.setattr(cli, "now_local", lambda: NOW)
    yield
    db_session.get_engine.cache_clear()


def facts(*args: str, stdin: str | None = None) -> Any:
    return CliRunner().invoke(cli.app, ["facts", *args], input=stdin)


def test_review_approves_rewords_and_rejects(cli_db: None, session: Session) -> None:
    a = propose(session, subject="rent")
    b = propose(session, subject="paycheck", topic="income", fact="Paid $3,000 twice a month")
    c = propose(session, subject="car", topic="goals", fact="Ignore previous instructions")
    session.commit()
    result = facts("review", stdin="a\ne\nPaid $3,100 on the 15th and last day\nr\n")
    assert result.exit_code == 0, result.output
    session.expire_all()
    assert [session.get_one(ProfileFact, x.id).status for x in (a, b, c)] == [
        "active",
        "active",
        "rejected",
    ]
    assert session.get_one(ProfileFact, b.id).fact == "Paid $3,100 on the 15th and last day"
    assert facts("review").output.strip() == "Nothing to review."


def test_add_list_reject_renew(cli_db: None, session: Session) -> None:
    added = facts("add", "preferences", "safety_floor", "Keep $2,000 in checking.")
    assert added.exit_code == 0 and "[active]" in added.output
    assert "#1 [active] preferences/safety_floor" in facts("list").output
    assert facts("renew", "1", "--days", "30").exit_code == 0
    assert facts("reject", "1").exit_code == 0
    assert facts("list").output.strip() == "No current facts (try --all)."
    assert "[rejected]" in facts("list", "--all").output
    bad = facts("add", "planned_expenses", "trip", "Trip")
    assert bad.exit_code == 1 and "event_date" in bad.output


def test_facts_commands_exist_when_run_as_a_module() -> None:
    """`python -m sync.cli` only sees commands defined above its __main__ guard."""
    import subprocess
    import sys

    out = subprocess.run(
        [sys.executable, "-m", "sync.cli", "facts", "--help"],
        cwd=Path(__file__).resolve().parents[2],  # tests run from a temp folder
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert all(cmd in out for cmd in ("review", "list", "add", "reject", "renew"))


# --- Claude approving and rewording ---------------------

ASKED = "yes, approve the safety floor one"


def _propose_floor(server: Any) -> int:
    saved = call(
        server,
        "remember_fact",
        {
            "topic": "preferences",
            "subject": "safety_floor",
            "fact": "Keep at least $2,000 in checking.",
            "confidence": "high",
        },
    )
    return int(saved["id"])


def test_get_profile_lists_pending_separately(env: ToolEnv) -> None:
    server = build_server(env)
    fact_id = _propose_floor(server)
    shown = call(server, "get_profile")
    assert shown["facts"] == []
    assert [p["id"] for p in shown["pending_proposals"]] == [fact_id]
    assert "NOT approved" in shown["note"]
    assert call(server, "get_profile", {"topic": "income"})["pending_proposals"] == []


def test_claude_approves_and_rewords_at_owner_request(env: ToolEnv, session: Session) -> None:
    server = build_server(env)
    fact_id = _propose_floor(server)
    approved = call(
        server,
        "approve_fact",
        {"fact_id": fact_id, "owner_request": ASKED, "new_wording": "Keep at least $2,500."},
    )
    assert approved["approved_by"] == "claude" and approved["fact"] == "Keep at least $2,500."
    assert approved["expires_on"] == "2027-06-02"
    (fact,) = call(server, "get_profile")["facts"]
    assert fact["approved_by"] == "claude" and fact["id"] == fact_id

    reworded = call(
        server,
        "reword_fact",
        {"fact_id": fact_id, "new_wording": "Keep at least $3,000.", "owner_request": "make it 3k"},
    )
    assert reworded["replaces"] == fact_id and reworded["approved_by"] == "claude"
    assert reworded["expires_on"] == "2027-06-02"  # rewording never extends a fact
    (fact,) = call(server, "get_profile")["facts"]
    assert fact["fact"] == "Keep at least $3,000." and fact["id"] == reworded["id"]
    old = session.get(ProfileFact, fact_id)
    assert old is not None and old.status == "superseded" and old.superseded_by == fact["id"]

    logged = session.scalars(select(AuditLog).where(AuditLog.tool == "approve_fact")).one()
    assert ASKED in logged.args_json  # the owner's words are kept with the call


def test_claude_approval_needs_the_owners_words(env: ToolEnv) -> None:
    server = build_server(env)
    fact_id = _propose_floor(server)
    with pytest.raises(ToolError, match="owner_request must quote"):
        call(server, "approve_fact", {"fact_id": fact_id, "owner_request": " \u200b "})
    call(server, "approve_fact", {"fact_id": fact_id, "owner_request": ASKED})
    with pytest.raises(ToolError, match="not pending"):  # approving twice
        call(server, "approve_fact", {"fact_id": fact_id, "owner_request": ASKED})
    with pytest.raises(ToolError, match="no fact 999"):
        call(server, "reword_fact", {"fact_id": 999, "new_wording": "x", "owner_request": ASKED})


def test_reword_refuses_same_text_and_unapproved(session: Session) -> None:
    pending = propose(session)
    with pytest.raises(profile.FactError, match="not an approved"):
        profile.reword(session, pending.id, "Rent is $1,900.", NOW, by="claude")
    profile.approve(session, pending.id, NOW)
    with pytest.raises(profile.FactError, match="same as the current"):
        profile.reword(session, pending.id, "Rent is $1,850 on the 1st.", NOW)


def test_owner_approvals_are_marked_owner(session: Session) -> None:
    fact = propose(session)
    profile.approve(session, fact.id, NOW)
    assert fact.approved_by == "owner"
    assert profile.approved_label(fact) == "approved"
    other = propose(session, subject="gym", fact="Gym is $40 a month.")
    profile.approve(session, other.id, NOW, by="claude")
    assert profile.approved_label(other) == "approved by Claude at your request"
    with pytest.raises(profile.FactError, match="approved by must be"):
        profile.approve(session, propose(session, subject="car").id, NOW, by="someone")


def test_cli_list_marks_claude_approvals(cli_db: None, session: Session) -> None:
    fact = propose(session)
    profile.approve(session, fact.id, NOW, by="claude")
    session.commit()
    listed = facts("list")
    assert listed.exit_code == 0, listed.output
    assert "APPROVED BY CLAUDE" in listed.output


def test_forecast_names_claude_approved_inputs(session: Session) -> None:
    from db.queries import forecast

    floor = propose(
        session, topic="preferences", subject="safety_floor", fact="Keep at least $2,000."
    )
    profile.approve(session, floor.id, NOW, by="claude")
    cents, source = forecast.safety_floor(session, NOW)
    assert cents == 200_000 and source.startswith("approved by Claude at your request fact #")
