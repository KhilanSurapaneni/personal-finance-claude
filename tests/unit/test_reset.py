"""reset-data: wipe synced and owner-entered data, keep bank connections."""

from __future__ import annotations

import datetime as dt
import sqlite3
import subprocess
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from db import profile
from db.models import (
    Account,
    Alert,
    AuditLog,
    CategoryRule,
    Holding,
    Institution,
    InvestmentTxn,
    Item,
    Obligation,
    ProfileFact,
    Security,
    SyncRun,
    TransferLink,
)
from sync import cli, reset
from tests import factories as f

LA = ZoneInfo("America/Los_Angeles")
NOW = dt.datetime(2026, 12, 6, 9, 0, tzinfo=LA)


def _count(session: Session, model: type) -> int:
    return session.scalar(select(func.count()).select_from(model)) or 0


@pytest.fixture
def filled(session: Session) -> Account:
    """One of every wiped row, plus an audit entry and a synced Item."""
    chk = f.account(session, name="Checking", mask="1111")
    card = f.account(session, type="credit", name="Card", mask="2222")
    brokerage = f.account(session, type="investment", name="Brokerage", mask="3333")
    out = f.txn(session, chk, 50_000, "2026-11-20")
    in_ = f.txn(session, card, -50_000, "2026-11-21")
    session.add(
        TransferLink(out_txn_id=out.id, in_txn_id=in_.id, rule="card_payment", confidence="high")
    )
    f.snapshot(session, chk, "2026-12-05", 250_000)
    sec = Security(plaid_security_id="sec_1", ticker="VTI", name="Total Market", type="etf")
    session.add(sec)
    session.flush()
    session.add(
        Holding(
            account_id=brokerage.id,
            security_id=sec.id,
            date=dt.date(2026, 12, 5),
            quantity=1.0,
            value_cents=30_000,
        )
    )
    session.add(
        InvestmentTxn(
            account_id=brokerage.id,
            security_id=sec.id,
            plaid_investment_transaction_id="inv_1",
            date=dt.date(2026, 11, 3),
            type="buy",
            amount_cents=30_000,
        )
    )
    session.add(SyncRun(item_id=chk.item_id, started_at=NOW, finished_at=NOW, added=2))
    session.add(Alert(type="reconcile_drift", key="acct:1", payload_json="{}"))
    session.add(
        Obligation(
            kind="rent",
            amount_cents=180_000,
            source="manual",
            label="Rent",
            due_date=dt.date(2027, 1, 1),
        )
    )
    session.add(CategoryRule(priority=10, match_merchant="ACME", bucket="Rent"))
    for text in ("Keep $1,000.", "Keep $2,000."):  # second supersedes the first
        profile.add_owner_fact(
            session, topic="preferences", subject="safety_floor", fact=text, now=NOW, zone=LA
        )
    session.add(
        AuditLog(
            ts=NOW, tool="get_overview", args_json="{}", duration_ms=5, caller="stdio", outcome="ok"
        )
    )
    for item in session.scalars(select(Item)):
        item.transactions_cursor = "cursor-abc"
        item.last_synced_at = NOW
        item.status = "needs_attention"
    session.commit()
    return chk


def test_reset_wipes_data_and_keeps_connections(session: Session, filled: Account) -> None:
    before_items = _count(session, Item)
    counts = reset.reset_data(session)
    session.commit()
    assert counts["transactions"] == 2 and counts["profile_facts"] == 2
    assert all(n >= 1 for n in counts.values()), counts
    for model in reset.WIPED:
        assert _count(session, model) == 0, model.__tablename__
    assert _count(session, Item) == before_items
    assert _count(session, Account) == 3 and _count(session, Institution) >= 1
    assert _count(session, AuditLog) == 1
    for item in session.scalars(select(Item)):
        assert item.transactions_cursor is None and item.last_synced_at is None
        assert item.status == "needs_attention"  # connection health is kept


def test_row_counts_change_nothing(session: Session, filled: Account) -> None:
    first = reset.row_counts(session)
    assert reset.row_counts(session) == first
    assert _count(session, ProfileFact) == 2


def test_backup_is_a_full_private_copy(tmp_path: Path, migrated_url: str, filled: Account) -> None:
    db_file = Path(migrated_url.removeprefix("sqlite:///"))
    copy = reset.backup(db_file, tmp_path / "backups", NOW)
    assert copy.name == "test-before-reset-20261206-090000.db"
    assert copy.stat().st_mode & 0o777 == 0o600
    conn = sqlite3.connect(f"file:{copy}?mode=ro", uri=True)  # opens read-only on its own
    try:
        assert conn.execute("select count(*) from transactions").fetchone() == (2,)
        assert conn.execute("pragma journal_mode").fetchone() == ("delete",)
    finally:
        conn.close()


@pytest.fixture
def cli_db(engine: Engine, migrated_url: str, monkeypatch: pytest.MonkeyPatch) -> Path:
    from common import config

    monkeypatch.setenv("DATABASE_URL", migrated_url)
    config.get_settings.cache_clear()
    monkeypatch.setattr(cli, "get_engine", lambda: engine)

    def no_plaid(*_: object) -> None:
        raise AssertionError("reset-data must not talk to Plaid")

    monkeypatch.setattr(cli, "_client", no_plaid)
    return Path(migrated_url.removeprefix("sqlite:///"))


def _sync_job(monkeypatch: pytest.MonkeyPatch, *, running: bool) -> None:
    def fake(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 0 if running else 113, "", "")

    monkeypatch.setattr(cli, "_launchctl", fake)


def test_cli_dry_run_by_default(
    cli_db: Path, session: Session, filled: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sync_job(monkeypatch, running=True)
    result = CliRunner().invoke(cli.app, ["reset-data"])
    assert result.exit_code == 0, result.output
    assert "transactions" in result.output and "Dry run" in result.output
    assert "audit log" in result.output
    assert _count(session, ProfileFact) == 2
    assert not (cli_db.parent / "backups").exists()


def test_cli_refuses_while_sync_job_runs(
    cli_db: Path, session: Session, filled: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sync_job(monkeypatch, running=True)
    result = CliRunner().invoke(cli.app, ["reset-data", "--yes-really"], input="reset data\n")
    assert result.exit_code == 1
    assert "launchd uninstall sync" in result.output
    assert _count(session, ProfileFact) == 2


def test_cli_wrong_phrase_cancels(
    cli_db: Path, session: Session, filled: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sync_job(monkeypatch, running=False)
    result = CliRunner().invoke(cli.app, ["reset-data", "--yes-really"], input="yes\n")
    assert result.exit_code == 1 and "Cancelled" in result.output
    assert _count(session, ProfileFact) == 2
    assert not (cli_db.parent / "backups").exists()


def test_cli_backs_up_then_wipes(
    cli_db: Path, session: Session, filled: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sync_job(monkeypatch, running=False)
    result = CliRunner().invoke(cli.app, ["reset-data", "--yes-really"], input="reset data\n")
    assert result.exit_code == 0, result.output
    backups = list((cli_db.parent / "backups").glob("test-before-reset-*.db"))
    assert len(backups) == 1
    with sqlite3.connect(backups[0]) as conn:
        assert conn.execute("select count(*) from profile_facts").fetchone() == (2,)
    session.expire_all()
    assert _count(session, ProfileFact) == 0 and _count(session, Item) >= 1
    assert _count(session, AuditLog) == 1
    assert "sync.cli sync" in result.output
