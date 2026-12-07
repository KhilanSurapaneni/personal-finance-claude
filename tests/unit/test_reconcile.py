"""Reconciliation (CLAUDE.md §6.5): balance change vs. transactions, alerts, notes."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Iterator

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from db import session as db_session
from db.migrate import ensure_views
from db.models import Account, Alert, Item, TransferLink
from db.queries import status
from sync import cli
from sync.reconcile import (
    SETTLE_DAYS,
    TOLERANCE_CENTS,
    WINDOW_DAYS,
    reconcile_account,
    reconcile_all,
)
from tests import factories as f

TODAY = dt.date(2026, 12, 10)
NOW = dt.datetime(2026, 12, 10, 18, 0, tzinfo=dt.UTC)


def d(day: int) -> dt.date:
    return dt.date(2026, 12, day)


# --- the arithmetic ---------------------------------------------------------------


def test_checking_balance_explained_by_transactions() -> None:
    # Rent + fee out of checking (Plaid positive = money out), paycheck in.
    r = reconcile_account(
        1,
        "depository",
        [(d(1), 612400), (d(5), 613818)],
        [(d(2), 121250), (d(2), 249), (d(4), -122917)],
        TODAY,
    )
    assert r.status == "ok" and r.balance_change_cents == 1418 == r.txn_change_cents
    assert (r.start, r.end) == (d(1), d(5))


def test_card_balance_moves_with_purchases_and_payments() -> None:
    r = reconcile_account(
        3, "credit", [(d(1), 194333), (d(5), 190000)], [(d(2), 1216), (d(3), -5549)], TODAY
    )
    assert r.status == "ok" and r.balance_change_cents == -4333


def test_missing_transaction_is_drift() -> None:
    r = reconcile_account(1, "depository", [(d(1), 500000), (d(5), 482474)], [], TODAY)
    assert r.status == "drift" and r.drift_cents == -17526


def test_small_differences_within_tolerance_are_ok() -> None:
    r = reconcile_account(
        1, "depository", [(d(1), 10000), (d(5), 10000 - TOLERANCE_CENTS)], [], TODAY
    )
    assert r.status == "ok"


def test_recent_snapshots_wait_for_transactions_to_arrive() -> None:
    """Balances lead transactions: a snapshot within SETTLE_DAYS isn't judged yet."""
    fresh = TODAY - dt.timedelta(days=SETTLE_DAYS - 1)
    r = reconcile_account(
        1, "depository", [(d(1), 500000), (d(5), 500000), (fresh, 400000)], [], TODAY
    )
    assert r.status == "ok" and r.end == d(5)


@pytest.mark.parametrize("day", [1, 5])
def test_transactions_on_a_boundary_day_count_either_way(day: int) -> None:
    """A snapshot is mid-day, so a txn on the first/last day can fall on either side."""
    with_txn = reconcile_account(
        1, "depository", [(d(1), 10000), (d(5), 7500)], [(d(day), 2500)], TODAY
    )
    without = reconcile_account(
        1, "depository", [(d(1), 10000), (d(5), 10000)], [(d(day), 2500)], TODAY
    )
    assert with_txn.status == "ok" and without.status == "ok"


def test_a_boundary_day_never_hides_a_real_gap() -> None:
    r = reconcile_account(1, "depository", [(d(1), 10000), (d(5), 0)], [(d(1), 2500)], TODAY)
    assert r.status == "drift" and r.drift_cents == -7500


@pytest.mark.parametrize(
    ("snaps", "type_", "status_"),
    [
        ([(d(1), 100)], "depository", "not_enough_history"),
        ([(d(1), 100), (d(2), None)], "depository", "not_enough_history"),
        ([(d(1), 100), (d(5), 900)], "investment", "not_checked"),
    ],
)
def test_cases_that_are_not_judged(
    snaps: list[tuple[dt.date, int | None]], type_: str, status_: str
) -> None:
    assert reconcile_account(1, type_, snaps, [], TODAY).status == status_


def test_window_starts_at_most_window_days_back() -> None:
    old = d(5) - dt.timedelta(days=WINDOW_DAYS + 1)
    r = reconcile_account(1, "depository", [(old, 0), (d(1), 10000), (d(5), 10000)], [], TODAY)
    assert r.start == d(1)


# --- alerts and what Claude is told -------------------------------------------------


@pytest.fixture
def checking(session: Session, migrated_url: str) -> Account:
    ensure_views(migrated_url)
    acct = f.account(session, name="Checking", mask="0042")
    f.snapshot(session, acct, "2026-12-01", 500000)
    f.snapshot(session, acct, "2026-12-05", 482474)  # $175.26 left with no transaction
    session.commit()
    return acct


def open_alerts(session: Session) -> list[Alert]:
    return list(session.scalars(select(Alert).where(Alert.dismissed_at.is_(None))))


def test_drift_opens_one_alert_and_tells_claude(session: Session, checking: Account) -> None:
    report = reconcile_all(session, TODAY, NOW)
    session.commit()
    assert report.opened == 1
    (alert,) = open_alerts(session)
    assert alert.type == "reconcile_drift" and alert.key == f"reconcile:{checking.id}"
    assert json.loads(alert.payload_json)["drift_cents"] == -17526
    note = "\n".join(status.data_quality(session, NOW))
    assert "Test Bank Checking (••0042)" in note and "-$175.26 unexplained" in note

    again = reconcile_all(session, TODAY, NOW)  # same problem: same alert, refreshed
    session.commit()
    assert again.opened == 0 and len(open_alerts(session)) == 1


def test_alert_closes_when_the_missing_transaction_arrives(
    session: Session, checking: Account
) -> None:
    reconcile_all(session, TODAY, NOW)
    f.txn(session, checking, 17526, "2026-12-03")
    report = reconcile_all(session, TODAY, NOW)
    session.commit()
    assert report.closed == 1 and open_alerts(session) == []
    assert "unexplained" not in "\n".join(status.data_quality(session, NOW))


def test_pending_and_removed_transactions_do_not_count(session: Session, checking: Account) -> None:
    f.txn(session, checking, 17526, "2026-12-03", pending=True)
    f.txn(session, checking, 17526, "2026-12-03", removed_at=NOW)
    (result,) = reconcile_all(session, TODAY, NOW).results
    assert result.status == "drift"


def test_revoked_items_are_skipped(session: Session, checking: Account) -> None:
    session.get_one(Item, checking.item_id).status = "revoked"
    assert reconcile_all(session, TODAY, NOW).results == []


def test_ledger_invariant_problems_raise_an_alert(session: Session, checking: Account) -> None:
    a = f.txn(session, checking, 1000, "2026-12-02", kind="transfer")
    b = f.txn(session, checking, 1000, "2026-12-02", kind="transfer")  # same sign: invalid
    session.add(TransferLink(out_txn_id=a.id, in_txn_id=b.id, rule="manual", confidence="high"))
    report = reconcile_all(session, TODAY, NOW)
    session.commit()
    assert report.invariant_problems
    assert any(x.type == "ledger_invariant" for x in open_alerts(session))
    assert "internal ledger check failed" in "\n".join(status.data_quality(session, NOW))


# --- CLI ------------------------------------------------------------------------------


@pytest.fixture
def cli_db(migrated_url: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("DATABASE_URL", migrated_url)
    db_session.get_engine.cache_clear()
    monkeypatch.setattr(cli, "now_local", lambda: NOW)
    yield
    db_session.get_engine.cache_clear()


def test_cli_reports_drift_and_fails(cli_db: None, checking: Account) -> None:
    result = CliRunner().invoke(cli.app, ["reconcile"])
    assert result.exit_code == 1
    assert "DRIFT" in result.output and "-175.26" in result.output


def test_cli_ok_when_everything_reconciles(
    cli_db: None, checking: Account, session: Session
) -> None:
    f.txn(session, checking, 17526, "2026-12-03")
    session.commit()
    result = CliRunner().invoke(cli.app, ["reconcile"])
    assert result.exit_code == 0, result.output
    assert " OK " in result.output
