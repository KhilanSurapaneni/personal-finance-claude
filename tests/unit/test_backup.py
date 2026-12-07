"""Nightly backups (Phase 5, chunk 29): consistent copy, restore check, retention."""

from __future__ import annotations

import datetime as dt
import os
import sqlite3
from pathlib import Path

import pytest
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from api.accounts import backup_payload
from db import backups
from db.models import Account
from sync import backup, cli
from sync.scheduler import BACKUP_JOB_ID, add_backup_job, build_scheduler
from tests import factories as f

TODAY = dt.date(2026, 12, 6)


def _db_file(url: str) -> Path:
    path = backups.sqlite_file(url)
    assert path is not None
    return path


@pytest.fixture
def with_rows(session: Session) -> Account:
    chk = f.account(session, name="Checking", mask="1111")
    f.txn(session, chk, 1_000, "2026-12-01")
    f.txn(session, chk, -5_000, "2026-12-02")
    session.commit()
    return chk


def test_backup_is_a_consistent_private_restorable_copy(
    migrated_url: str, with_rows: Account
) -> None:
    db_file = _db_file(migrated_url)
    report = backup.run_backup(db_file, TODAY)
    assert report.path == db_file.parent / "backups" / f"{db_file.stem}-2026-12-06.db"
    assert report.path.stat().st_mode & 0o777 == 0o600
    assert not report.path.with_name(report.path.name + ".tmp").exists()
    conn = sqlite3.connect(f"file:{report.path}?mode=ro", uri=True)  # no WAL side files needed
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        assert conn.execute("SELECT count(*) FROM transactions").fetchone()[0] == 2
    finally:
        conn.close()
    assert report.rows >= 2 and report.tables > 10


def test_same_day_backup_replaces_the_file(migrated_url: str, with_rows: Account) -> None:
    db_file = _db_file(migrated_url)
    backup.run_backup(db_file, TODAY)
    backup.run_backup(db_file, TODAY)
    assert [b.day for b in backups.list_nightly(db_file)] == [TODAY]


def test_restore_check_catches_missing_rows_and_tables(
    migrated_url: str, with_rows: Account
) -> None:
    db_file = _db_file(migrated_url)
    dest = db_file.parent / "copy.db"
    counts = backup.copy_database(db_file, dest)
    assert backup.check_restore(dest, counts) == []
    assert backup.check_restore(dest, {**counts, "transactions": 3}) == [
        "table transactions has 2 rows, expected 3"
    ]
    assert backup.check_restore(dest, {**counts, "ghost": 0}) == ["table ghost is missing"]


def test_failed_check_leaves_no_backup(
    migrated_url: str, with_rows: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = _db_file(migrated_url)
    monkeypatch.setattr(backup, "check_restore", lambda copy, expected: ["integrity check: bad"])
    with pytest.raises(backup.BackupError, match="restore check failed"):
        backup.run_backup(db_file, TODAY)
    assert backups.list_nightly(db_file) == []


def test_missing_database_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(backup.BackupError, match="no database"):
        backup.run_backup(tmp_path / "nope.db", TODAY)


def _fake(folder: Path, stem: str, day: dt.date) -> backups.BackupFile:
    path = folder / f"{stem}-{day.isoformat()}.db"
    path.write_bytes(b"x")
    return backups.BackupFile(day=day, path=path, size_bytes=1)


def test_retention_keeps_30_days_and_12_month_ends(tmp_path: Path) -> None:
    db_file = tmp_path / "finance.db"
    db_file.write_bytes(b"")
    folder = tmp_path / "backups"
    folder.mkdir()
    start = dt.date(2025, 1, 1)
    days = [start + dt.timedelta(days=i) for i in range(0, 700)]  # ~23 months, daily
    for d in days:
        _fake(folder, "finance", d)
    reset_copy = folder / "finance-before-reset-20250101-090000.db"
    reset_copy.write_bytes(b"x")
    other_db = _fake(folder, "sandbox", start)  # another database's backups: untouched

    removed = backup.prune(db_file)

    kept = sorted(b.day for b in backups.list_nightly(db_file))
    newest = days[-1]
    daily = {newest - dt.timedelta(days=i) for i in range(30)}
    assert daily <= set(kept)
    month_ends = [d for d in kept if d not in daily]
    assert len({(d.year, d.month) for d in kept}) == 12
    assert all((d + dt.timedelta(days=1)).day == 1 for d in month_ends)  # last day of a month
    assert len(removed) == len(days) - len(kept)
    assert reset_copy.exists() and other_db.path.exists()


def test_is_due_and_summary(migrated_url: str, with_rows: Account) -> None:
    db_file = _db_file(migrated_url)
    now = dt.datetime.now(dt.UTC)
    assert backup.is_due(db_file, now, max_age=dt.timedelta(hours=24))
    assert backups.summary(db_file, now)["stale"] is True
    report = backup.run_backup(db_file, TODAY)
    assert not backup.is_due(db_file, now, max_age=dt.timedelta(hours=24))
    info = backups.summary(db_file, now)
    assert info["count"] == 1 and info["stale"] is False
    old = (now - dt.timedelta(days=3)).timestamp()
    os.utime(report.path, (old, old))
    assert backup.is_due(db_file, now, max_age=dt.timedelta(hours=24))
    payload = backup_payload(db_file, now)
    assert payload["stale"] is True and payload["count"] == 1
    assert str(db_file.parent) not in str(payload)  # no local paths in the API


def test_unsupported_database_has_no_backups() -> None:
    assert backups.sqlite_file("postgresql://localhost/finance") is None
    assert backup_payload(None, dt.datetime.now(dt.UTC))["supported"] is False


def test_backup_job_runs_nightly_and_catches_up() -> None:
    scheduler = build_scheduler(lambda: None)
    add_backup_job(scheduler, lambda: None, run_now=True)
    job = scheduler.get_job(BACKUP_JOB_ID)
    assert job is not None and job.next_run_time is not None
    assert job.coalesce is True and job.misfire_grace_time is None
    assert str(job.trigger).startswith("cron[") and "hour='3'" in str(job.trigger)


def test_cli_backup_and_list(
    migrated_url: str, with_rows: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", migrated_url)
    runner = CliRunner()
    result = runner.invoke(cli.app, ["backup"])
    assert result.exit_code == 0, result.output
    assert "restore check ok" in result.output
    listing = runner.invoke(cli.app, ["backup", "list"])
    assert listing.exit_code == 0 and "1 backup(s)" in listing.output
    assert backups.list_nightly(_db_file(migrated_url))  # the test database, not the repo's
