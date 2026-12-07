"""Audit log: append-only storage, one row per tool call, right caller.

Also scans every tool's output to prove third-party text (merchant names,
descriptions) only ever appears under ``untrusted_text`` (CLAUDE.md §7.4).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import DatabaseError
from starlette.testclient import TestClient
from typer.testing import CliRunner

from db.models import AuditLog
from db.session import make_audit_engine, make_engine, make_session_factory
from evals.fixture import NOW, TXNS, build_fixture_db
from evals.run_evals import _env
from mcp_server.audit import MAX_ARGS_CHARS, AuditSink, args_json, row_count
from mcp_server.http_app import build_http_app
from mcp_server.server import build_server
from mcp_server.tools._common import ToolEnv
from tests.unit.test_http_auth import EMAIL, HOST, RPC_HEADERS, auth, verifier


@pytest.fixture
def url(tmp_path: Path) -> str:
    return build_fixture_db(tmp_path / "audit.db")


@pytest.fixture
def audit_engine(url: str) -> Iterator[Engine]:
    eng = make_audit_engine(url)
    yield eng
    eng.dispose()


@pytest.fixture
def env(url: str, audit_engine: Engine) -> ToolEnv:
    base = _env(url, NOW, categories=False)
    return ToolEnv(
        session_factory=base.session_factory,
        now=base.now,
        audit=AuditSink(make_session_factory(audit_engine)),
    )


def audit_rows(url: str) -> list[AuditLog]:
    with make_session_factory(make_engine(url, read_only=True))() as s:
        return list(s.scalars(select(AuditLog).order_by(AuditLog.id)))


def call(server: Any, name: str, args: dict[str, Any] | None = None) -> Any:
    return asyncio.run(server.call_tool(name, args or {}))


# --- the append-only connection -------------------------------------------------

INSERT = (
    "INSERT INTO audit_log (ts, tool, args_json, duration_ms, caller, outcome, "
    "created_at, updated_at) VALUES ('2026-12-03 00:00:00', 't', '{}', 1, 'x', 'ok', "
    "'2026-12-03 00:00:00', '2026-12-03 00:00:00')"
)


def test_audit_connection_can_append(audit_engine: Engine) -> None:
    with audit_engine.begin() as conn:
        conn.execute(text(INSERT))
        assert conn.execute(text("SELECT count(*) FROM audit_log")).scalar_one() == 1


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM transactions",
        "SELECT * FROM v_ledger",
        "UPDATE transactions SET amount_cents = 0",
        "DELETE FROM transactions",
        "INSERT INTO category_rules (priority, bucket, match_merchant, enabled, created_at, "
        "updated_at) VALUES (1, 'Rent', 'x', 1, '2026-01-01', '2026-01-01')",
        "UPDATE audit_log SET tool = 'x'",
        "DELETE FROM audit_log",
        "DROP TABLE audit_log",
        "CREATE TABLE evil (x INTEGER)",
        "ATTACH DATABASE ':memory:' AS other",
        "PRAGMA query_only = OFF",
    ],
)
def test_audit_connection_can_do_nothing_else(audit_engine: Engine, sql: str) -> None:
    with pytest.raises(DatabaseError), audit_engine.begin() as conn:
        conn.execute(text(sql))


def test_triggers_block_edits_even_for_full_access(url: str, audit_engine: Engine) -> None:
    with audit_engine.begin() as conn:
        conn.execute(text(INSERT))
    full = make_engine(url)
    for sql in ("UPDATE audit_log SET caller = 'someone else'", "DELETE FROM audit_log"):
        with pytest.raises(DatabaseError, match="append-only"), full.begin() as conn:
            conn.execute(text(sql))
    full.dispose()


# --- every tool call is recorded --------------------------------------------------


def test_each_call_recorded_with_args_rows_and_caller(env: ToolEnv, url: str) -> None:
    server = build_server(env)
    call(server, "get_overview")
    call(server, "search_transactions", {"start": "2026-10-01", "end": "2026-10-31"})
    call(server, "cash_flow", {"months": 3})
    rows = audit_rows(url)
    assert [r.tool for r in rows] == ["get_overview", "search_transactions", "cash_flow"]
    assert all(r.caller == "stdio" and r.outcome == "ok" for r in rows)
    assert rows[0].row_count is None  # a single summary
    assert rows[1].row_count == 8  # October's non-transfer transactions
    assert rows[2].row_count == 3  # three months
    assert json.loads(rows[1].args_json)["start"] == "2026-10-01"
    assert all(r.duration_ms >= 0 for r in rows)


def test_bad_input_recorded_as_error(env: ToolEnv, url: str) -> None:
    server = build_server(env)
    with pytest.raises(Exception, match="months"):
        call(server, "cash_flow", {"months": 0})
    (row,) = audit_rows(url)
    assert row.outcome == "error" and row.error is not None and row.error.startswith("input:")


def test_audit_never_stores_results(env: ToolEnv, url: str) -> None:
    call(build_server(env), "search_transactions", {"start": "2026-09-01", "end": "2026-11-30"})
    stored = " ".join(f"{r.args_json} {r.error}" for r in audit_rows(url))
    assert "NETFLIX" not in stored and "APPFOLIO" not in stored


def test_http_calls_record_the_signed_in_email(env: ToolEnv, url: str) -> None:
    app = build_http_app(build_server(env), verifier(), public_host=HOST, rate_per_min=10)
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "get_accounts", "arguments": {}},
    }
    with TestClient(app, base_url=f"https://{HOST}") as client:  # type: ignore[arg-type]
        assert client.post("/mcp", json=body, headers={**RPC_HEADERS, **auth()}).status_code == 200
    (row,) = audit_rows(url)
    assert row.caller == f"http:{EMAIL}" and row.tool == "get_accounts" and row.row_count == 5


def test_audit_failure_does_not_break_the_tool(env: ToolEnv, url: str) -> None:
    broken = AuditSink(make_session_factory(make_audit_engine(f"sqlite:///{url[10:]}.missing/x")))
    server = build_server(ToolEnv(session_factory=env.session_factory, now=env.now, audit=broken))
    assert call(server, "get_overview").structured_content is not None


def test_helpers() -> None:
    assert row_count({"accounts": [1, 2], "data_quality": ["x"]}) == 2
    assert row_count({"balances": {}}) is None and row_count(None) is None
    assert len(args_json({"query": "x" * 5000})) == MAX_ARGS_CHARS
    assert args_json({"start": "2026-10-01", "account_id": None}) == '{"start":"2026-10-01"}'


# --- CLI ------------------------------------------------------------------------


def test_cli_shows_recent_calls(env: ToolEnv, url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from db import session as db_session
    from sync import cli

    call(build_server(env), "net_worth_history", {"months": 3})
    monkeypatch.setenv("DATABASE_URL", url)
    db_session.get_engine.cache_clear()
    try:
        result = CliRunner().invoke(cli.app, ["audit"])
    finally:
        db_session.get_engine.cache_clear()
    assert result.exit_code == 0, result.output
    assert "net_worth_history" in result.output and "stdio" in result.output


# --- third-party text stays inside untrusted_text ---------------------------------

THIRD_PARTY = {s for row in TXNS for s in (row[3], row[4]) if s}

EVERY_TOOL: list[tuple[str, dict[str, Any]]] = [
    ("get_overview", {}),
    ("get_accounts", {}),
    (
        "search_transactions",
        {"start": "2026-09-01", "end": "2026-11-30", "limit": 500, "include_transfers": True},
    ),
    ("cash_flow", {"months": 3}),
    ("spending_by_category", {"start": "2026-09-01", "end": "2026-11-30", "level": "detailed"}),
    ("recurring_charges", {}),
    ("net_worth_history", {"months": 3}),
    ("get_profile", {}),
    ("upcoming_obligations", {"days": 60}),
    ("forecast_cash", {"days": 30, "planned_purchase_usd": 500}),
    ("get_holdings", {}),
    ("transfer_review_queue", {"limit": 100}),
]


def _trusted_strings(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        for key, item in value.items():
            if key != "untrusted_text":
                yield key
                yield from _trusted_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _trusted_strings(item)
    elif isinstance(value, str):
        yield value


def test_third_party_text_only_under_untrusted_text(env: ToolEnv) -> None:
    server = build_server(env)
    tools = {t.name for t in asyncio.run(server.list_tools())}
    assert tools == {name for name, _ in EVERY_TOOL}  # a new tool must be added here
    seen_untrusted = False
    for name, args in EVERY_TOOL:
        result = call(server, name, args).structured_content
        seen_untrusted |= "untrusted_text" in json.dumps(result)
        for s in _trusted_strings(result):
            leaked = [t for t in THIRD_PARTY if t == s or (len(t) >= 5 and t in s)]
            assert not leaked, f"{name}: third-party text {leaked} outside untrusted_text"
    assert seen_untrusted  # the scan actually saw third-party text somewhere
