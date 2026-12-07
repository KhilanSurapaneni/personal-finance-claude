"""First run (Phase 6a, chunk 46): setup progress for the dashboard and Claude."""

from __future__ import annotations

import asyncio
import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DatabaseError
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from api.app import create_app
from common.config import PlaidEnv
from db.models import Account, Institution, Item, SetupState, Transaction
from db.queries.setup import keys_key, setup_progress
from db.session import (
    make_dashboard_engine,
    make_engine,
    make_profile_engine,
    make_session_factory,
)
from mcp_server.server import build_server
from mcp_server.tools._common import ToolEnv
from sync import cli, secrets, setup_state

NOW = dt.datetime(2026, 12, 6, 10, 0, tzinfo=ZoneInfo("America/Los_Angeles"))
SECRET = "0123456789abcdef0123456789abcd"  # pragma: allowlist secret  # gitleaks:allow
CLIENT_ID = "5f3c2a1b0e9d8c7b6a5f4e3d"  # pragma: allowlist secret
runner = CliRunner()


def _mark(session: Session, env: str, done: bool = True) -> None:
    session.add(SetupState(key=keys_key(env), done=done, checked_at=NOW))
    session.commit()


def _item(session: Session, *, synced: bool = False, source: str = "plaid") -> Account:
    inst = Institution(plaid_institution_id=f"ins_{source}", name="Test Bank")
    session.add(inst)
    session.flush()
    item = Item(
        institution_id=inst.id,
        plaid_item_id=f"item_{source}",
        plaid_env="sandbox",
        source=source,
        last_synced_at=NOW.astimezone(dt.UTC) if synced else None,
    )
    session.add(item)
    session.flush()
    acct = Account(
        item_id=item.id, plaid_account_id=f"a_{source}", name="Checking", type="depository"
    )
    session.add(acct)
    session.commit()
    return acct


def test_fresh_install_starts_at_keys(session: Session) -> None:
    progress = setup_progress(session, "production")
    assert progress.stage == "keys"
    assert not progress.ready
    nxt = progress.next_step
    assert nxt is not None and nxt.key == "keys"
    assert nxt.command == "uv run python -m sync.cli secrets set-plaid --env production"
    assert [s.done for s in progress.steps] == [False, True, False, False]


def test_keys_for_another_environment_dont_count(session: Session) -> None:
    _mark(session, "sandbox")
    assert setup_progress(session, "production").stage == "keys"
    assert setup_progress(session, "sandbox").stage == "link"


def test_keys_recorded_missing_dont_count(session: Session) -> None:
    _mark(session, "production", done=False)
    assert setup_progress(session, "production").stage == "keys"


def test_linked_but_not_synced(session: Session) -> None:
    _item(session)
    progress = setup_progress(session, "production")
    assert progress.stage == "first_sync"  # a linked bank means keys were stored
    assert progress.next_step is not None
    assert progress.next_step.command == "uv run python -m sync.cli sync"


def test_synced_is_ready(session: Session) -> None:
    _item(session, synced=True)
    progress = setup_progress(session, "production")
    assert progress.ready
    assert progress.next_step is None
    assert progress.as_dict()["next_step"] is None


def test_csv_import_with_transactions_is_ready(session: Session) -> None:
    acct = _item(session, source="csv")
    session.add(
        Transaction(
            account_id=acct.id,
            plaid_transaction_id="t1",
            date=dt.date(2026, 12, 1),
            amount_cents=1_250,
            raw_name="Coffee",
        )
    )
    session.commit()
    assert setup_progress(session, "production").ready


def test_revoked_items_dont_count(session: Session) -> None:
    _item(session, synced=True)
    session.execute(text("UPDATE items SET status = 'revoked'"))
    session.commit()
    assert setup_progress(session, "production").stage == "keys"


def test_container_commands(session: Session) -> None:
    steps = {
        s["key"]: s["command"]
        for s in setup_progress(session, "production", in_container=True).as_dict()["steps"]
    }
    prefix = "docker compose --env-file .env -f deploy/docker-compose.yml run --rm"
    assert steps["keys"] == f"{prefix} sync python -m sync.cli secrets set-plaid --env production"
    assert steps["link"] == (
        f"{prefix} -p 127.0.0.1:8611:8611 sync python -m sync.cli link --no-open --container"
    )
    assert steps["database"] is None  # done: no command
    wizard = setup_progress(session, "production", in_container=True).as_dict()["wizard"]
    assert wizard.endswith("sync python -m sync.cli setup")
    assert setup_progress(session, "production").as_dict()["wizard"] == (
        "uv run python -m sync.cli setup"
    )


# --- sync records whether keys are stored -------------------------------------------


def test_record_plaid_keys(session: Session) -> None:
    found = setup_state.record_plaid_keys(session, NOW)
    session.commit()
    assert found == {PlaidEnv.SANDBOX: False, PlaidEnv.PRODUCTION: False}
    secrets.set_plaid_credentials(CLIENT_ID, SECRET, PlaidEnv.PRODUCTION)
    setup_state.record_plaid_keys(session, NOW)
    session.commit()
    rows = {r.key: r.done for r in session.query(SetupState)}
    assert rows == {"plaid_keys:sandbox": False, "plaid_keys:production": True}
    assert setup_progress(session, "production").stage == "link"


def test_unreadable_store_is_left_alone(session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    _mark(session, "production")

    def broken(_env: PlaidEnv) -> bool:
        raise setup_state.SecretFileError("no age key")

    monkeypatch.setattr(secrets, "has_plaid_credentials", broken)
    assert setup_state.record_plaid_keys(session, NOW) == {}
    session.commit()
    assert session.get(SetupState, "plaid_keys:production").done is True  # type: ignore[union-attr]


@pytest.fixture
def cli_db(engine: Engine, migrated_url: str, monkeypatch: pytest.MonkeyPatch) -> Engine:
    from common import config

    monkeypatch.setenv("DATABASE_URL", migrated_url)
    config.get_settings.cache_clear()
    monkeypatch.setattr(cli, "get_engine", lambda: engine)
    return engine


def test_set_plaid_records_keys(cli_db: Engine) -> None:
    result = runner.invoke(
        cli.app, ["secrets", "set-plaid", "--env", "sandbox"], input=f"{CLIENT_ID}\n{SECRET}\n"
    )
    assert result.exit_code == 0, result.output
    with make_session_factory(cli_db)() as s:
        assert setup_progress(s, "sandbox").stage == "link"
        assert SECRET not in str([(r.key, r.done) for r in s.query(SetupState)])


def test_set_plaid_doesnt_create_a_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from common import config

    target = tmp_path / "sandbox.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{target}")
    config.get_settings.cache_clear()
    result = runner.invoke(
        cli.app, ["secrets", "set-plaid", "--env", "sandbox"], input=f"{CLIENT_ID}\n{SECRET}\n"
    )
    assert result.exit_code == 0, result.output
    assert not target.exists()


def test_db_upgrade_records_keys(cli_db: Engine) -> None:
    secrets.set_plaid_credentials(CLIENT_ID, SECRET, PlaidEnv.PRODUCTION)
    result = runner.invoke(cli.app, ["db", "upgrade"])
    assert result.exit_code == 0, result.output
    with make_session_factory(cli_db)() as s:
        assert setup_progress(s, "production").stage == "link"


# --- only sync writes it ------------------------------------------------------------


@pytest.mark.parametrize("make", [make_profile_engine, make_dashboard_engine])
def test_claude_and_dashboard_cant_write_setup_state(migrated_url: str, make: object) -> None:
    eng = make(migrated_url)  # type: ignore[operator]
    try:
        with make_session_factory(eng)() as s, pytest.raises(DatabaseError):
            s.execute(
                text(
                    "INSERT INTO setup_state (key, done, checked_at, created_at, updated_at) "
                    "VALUES ('plaid_keys:production', 1, '2026-12-06', '2026-12-06', '2026-12-06')"
                )
            )
            s.commit()
    finally:
        eng.dispose()


# --- the dashboard and Claude on a fresh install ------------------------------------


def _read_only(url: str) -> Engine:
    return make_engine(url, read_only=True)


def test_api_status_on_a_fresh_install(migrated_url: str) -> None:
    app = create_app(make_session_factory(_read_only(migrated_url)), lambda: NOW,
                     plaid_env="production")  # fmt: skip
    client = TestClient(app, base_url="http://localhost")
    body = client.get("/api/status").json()
    assert body["stage"] == "keys"
    assert body["next_step"]["key"] == "keys"
    assert body["as_of"] is None
    health = client.get("/api/health").json()
    assert health["setup"]["stage"] == "keys"


def _env(url: str) -> ToolEnv:
    return ToolEnv(
        session_factory=make_session_factory(_read_only(url)),
        now=lambda: NOW,
        plaid_env="production",
        profile_writer=make_session_factory(make_profile_engine(url)),
    )


def _call(env: ToolEnv, tool: str, args: dict[str, object] | None = None) -> dict[str, object]:
    out = asyncio.run(build_server(env).call_tool(tool, args or {})).structured_content
    assert isinstance(out, dict)
    return out


DATA_TOOLS: list[tuple[str, dict[str, object]]] = [
    ("get_overview", {}),
    ("get_accounts", {}),
    ("search_transactions", {"start": "2026-11-01", "end": "2026-11-30"}),
    ("cash_flow", {}),
    ("spending_by_category", {"start": "2026-11-01", "end": "2026-11-30"}),
    ("recurring_charges", {}),
    ("net_worth_history", {}),
    ("upcoming_obligations", {}),
    ("forecast_cash", {}),
    ("get_holdings", {}),
    ("transfer_review_queue", {}),
]


@pytest.mark.parametrize(("tool", "args"), DATA_TOOLS)
def test_claude_tools_explain_setup_instead_of_zeros(
    migrated_url: str, tool: str, args: dict[str, object]
) -> None:
    out = _call(_env(migrated_url), tool, args)
    setup = out["setup"]
    assert isinstance(setup, dict) and setup["stage"] == "keys"
    assert "sync.cli secrets set-plaid --env production" in str(setup["next_step"])
    assert not {"balances", "transactions", "months", "accounts", "positions"} & set(out)


def test_profile_tools_work_before_any_bank(migrated_url: str) -> None:
    env = _env(migrated_url)
    _call(
        env,
        "remember_fact",
        {
            "topic": "goals",
            "subject": "house",
            "fact": "Saving for a house.",
            "confidence": "medium",
        },
    )
    out = _call(env, "get_profile")
    assert "setup" not in out
    assert out["pending_review"] == 1


def test_claude_sees_numbers_once_synced(migrated_url: str) -> None:
    with make_session_factory(make_engine(migrated_url))() as s:
        _item(s, synced=True)
    out = _call(_env(migrated_url), "get_overview")
    assert "setup" not in out
    assert "balances" in out


def test_not_synced_yet_is_not_an_error(session: Session) -> None:
    from db.queries.status import data_quality

    _item(session)
    assert any("hasn't synced yet" in n for n in data_quality(session, NOW))
    session.execute(text("UPDATE items SET last_error = 'ITEM_LOGIN_REQUIRED'"))
    session.commit()
    assert any(
        "never synced successfully (ITEM_LOGIN_REQUIRED)" in n for n in data_quality(session, NOW)
    )
