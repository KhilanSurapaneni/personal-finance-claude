"""Sync worker: cursor handling, upserts, soft deletes, atomicity, errors, balances."""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session, sessionmaker

from common.config import PlaidEnv
from db.models import Account, BalanceSnapshot, Item, SyncRun, Transaction
from db.session import make_session_factory
from sync import secrets, worker
from sync.linking import register_linked_item
from sync.plaid_client import PlaidError, SyncPage
from tests.fakes import FakePlaid, ptxn

ENV = PlaidEnv.SANDBOX
DAY = dt.date(2026, 11, 30)


@pytest.fixture
def factory(engine: Engine) -> sessionmaker[Session]:
    return make_session_factory(engine)


@pytest.fixture
def plaid() -> FakePlaid:
    return FakePlaid()


@pytest.fixture
def item_id(factory: sessionmaker[Session], plaid: FakePlaid) -> int:
    with factory() as s:
        return register_linked_item(s, plaid, ENV, "public-sandbox-x").item_id  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def fixed_day(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "today_local", lambda: DAY)


def run(
    factory: sessionmaker[Session], plaid: FakePlaid, item_id: int, **kw: Any
) -> worker.SyncResult:
    return worker.sync_item(factory, plaid, ENV, item_id, **kw)  # type: ignore[arg-type]


def txns(factory: sessionmaker[Session]) -> dict[str, Transaction]:
    with factory() as s:
        return {t.plaid_transaction_id: t for t in s.scalars(select(Transaction))}


def item(factory: sessionmaker[Session], item_id: int) -> Item:
    with factory() as s:
        found = s.get(Item, item_id)
        assert found is not None
        return found


# ---------------------------------------------------------------- happy paths


def test_initial_multi_page_sync_saves_rows_and_cursor(factory, plaid, item_id) -> None:  # type: ignore[no-untyped-def]
    plaid.pages = [
        SyncPage(added=[ptxn("t1", 4.5), ptxn("t2", 12.34)], next_cursor="c1", has_more=True),
        SyncPage(
            added=[ptxn("t3", -2500.0, account_id="acc_chk")],
            next_cursor="c2",
            has_more=False,
            update_status="HISTORICAL_UPDATE_COMPLETE",
        ),
    ]
    result = run(factory, plaid, item_id)
    assert result.ok and (result.added, result.modified, result.removed) == (3, 0, 0)
    assert result.update_status == "HISTORICAL_UPDATE_COMPLETE"
    assert plaid.cursors_seen == [None, "c1"]
    rows = txns(factory)
    assert {k: v.amount_cents for k, v in rows.items()} == {"t1": 450, "t2": 1234, "t3": -250_000}
    it = item(factory, item_id)
    assert (
        it.transactions_cursor == "c2" and it.last_synced_at is not None and it.last_error is None
    )


def test_next_sync_resumes_from_stored_cursor(factory, plaid, item_id) -> None:  # type: ignore[no-untyped-def]
    plaid.pages = [SyncPage(added=[ptxn("t1", 1.0)], next_cursor="c1")]
    run(factory, plaid, item_id)
    plaid.pages = [SyncPage(added=[ptxn("t2", 2.0)], next_cursor="c2")]
    run(factory, plaid, item_id)
    assert plaid.cursors_seen == [None, "c1"]
    assert set(txns(factory)) == {"t1", "t2"}


def test_modified_updates_and_removed_soft_deletes(factory, plaid, item_id) -> None:  # type: ignore[no-untyped-def]
    plaid.pages = [SyncPage(added=[ptxn("t1", 10.0), ptxn("t2", 20.0)], next_cursor="c1")]
    run(factory, plaid, item_id)
    plaid.pages = [
        SyncPage(
            modified=[ptxn("t1", 11.0, merchant="Blue Bottle Coffee")],
            removed=[{"transaction_id": "t2", "account_id": "acc_chk"}],
            next_cursor="c2",
        )
    ]
    result = run(factory, plaid, item_id)
    assert (result.added, result.modified, result.removed) == (0, 1, 1)
    rows = txns(factory)
    assert rows["t1"].amount_cents == 1100 and rows["t1"].merchant_name == "Blue Bottle Coffee"
    assert rows["t2"].removed_at is not None  # kept, not deleted


def test_re_added_transaction_is_restored(factory, plaid, item_id) -> None:  # type: ignore[no-untyped-def]
    plaid.pages = [SyncPage(added=[ptxn("t1", 10.0)], next_cursor="c1")]
    run(factory, plaid, item_id)
    plaid.pages = [SyncPage(removed=[{"transaction_id": "t1"}], next_cursor="c2")]
    run(factory, plaid, item_id)
    plaid.pages = [SyncPage(added=[ptxn("t1", 10.0)], next_cursor="c3")]
    run(factory, plaid, item_id)
    assert txns(factory)["t1"].removed_at is None


def test_replaying_the_same_page_is_idempotent(factory, plaid, item_id) -> None:  # type: ignore[no-untyped-def]
    page = SyncPage(added=[ptxn("t1", 10.0)], next_cursor="c1")
    plaid.pages = [page]
    run(factory, plaid, item_id)
    with factory() as s:
        s.execute(text("UPDATE items SET transactions_cursor = NULL"))
        s.commit()
    plaid.pages = [page]
    run(factory, plaid, item_id)
    assert len(txns(factory)) == 1


def test_pending_then_posted_shows_once_in_ledger(factory, plaid, item_id) -> None:  # type: ignore[no-untyped-def]
    plaid.pages = [SyncPage(added=[ptxn("p1", 8.25, pending=True)], next_cursor="c1")]
    run(factory, plaid, item_id)
    plaid.pages = [
        SyncPage(
            added=[ptxn("t9", 9.25, date="2026-11-12", pending_transaction_id="p1")],
            removed=[{"transaction_id": "p1"}],
            next_cursor="c2",
        )
    ]
    run(factory, plaid, item_id)
    with factory() as s:
        ledger = s.execute(text("SELECT amount_cents, pending FROM v_ledger")).all()
    assert ledger == [(925, 0)]  # tip-adjusted posted amount, pending copy hidden


def test_hooks_receive_touched_ids_in_same_transaction(factory, plaid, item_id) -> None:  # type: ignore[no-untyped-def]
    seen: list[set[int]] = []

    def hook(session: Session, ids: set[int]) -> None:
        seen.append(ids)
        for t in session.scalars(select(Transaction).where(Transaction.id.in_(ids))):
            t.kind = "spend"

    plaid.pages = [SyncPage(added=[ptxn("t1", 1.0), ptxn("t2", 2.0)], next_cursor="c1")]
    run(factory, plaid, item_id, hooks=[hook])
    assert len(seen) == 1 and len(seen[0]) == 2
    assert {t.kind for t in txns(factory).values()} == {"spend"}


def test_new_account_in_sync_response_is_created(factory, plaid, item_id) -> None:  # type: ignore[no-untyped-def]
    new_acct = {
        "account_id": "acc_sav",
        "name": "Savings",
        "mask": "3333",
        "type": "depository",
        "subtype": "savings",
    }
    plaid.pages = [
        SyncPage(
            added=[ptxn("t1", -50.0, account_id="acc_sav")], accounts=[new_acct], next_cursor="c1"
        )
    ]
    assert run(factory, plaid, item_id).ok
    with factory() as s:
        assert (
            s.scalars(select(Account).where(Account.plaid_account_id == "acc_sav")).one().mask
            == "3333"
        )


def test_unknown_account_triggers_account_refresh(factory, plaid, item_id) -> None:  # type: ignore[no-untyped-def]
    plaid.accounts.append(
        {"account_id": "acc_new", "name": "New", "mask": "4444", "type": "credit"}
    )
    plaid.pages = [SyncPage(added=[ptxn("t1", 5.0, account_id="acc_new")], next_cursor="c1")]
    assert run(factory, plaid, item_id).ok
    assert "get_accounts" in plaid.calls


# ---------------------------------------------------------------- failure handling


def test_mutation_during_pagination_restarts_from_stored_cursor(factory, plaid, item_id) -> None:  # type: ignore[no-untyped-def]
    mutation = PlaidError("TRANSACTIONS_ERROR", "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION")
    plaid.pages = [
        SyncPage(added=[ptxn("t1", 1.0)], next_cursor="c1", has_more=True),
        mutation,
        SyncPage(added=[ptxn("t1", 1.0)], next_cursor="c1", has_more=True),
        SyncPage(added=[ptxn("t2", 2.0)], next_cursor="c2"),
    ]
    result = run(factory, plaid, item_id)
    assert result.ok and result.added == 2
    assert plaid.cursors_seen == [None, "c1", None, "c1"]
    assert set(txns(factory)) == {"t1", "t2"}


def test_failure_mid_sync_writes_nothing_and_keeps_cursor(factory, plaid, item_id) -> None:  # type: ignore[no-untyped-def]
    plaid.pages = [SyncPage(added=[ptxn("t1", 1.0)], next_cursor="c1")]
    run(factory, plaid, item_id)
    plaid.pages = [
        SyncPage(added=[ptxn("t2", 2.0)], next_cursor="c2", has_more=True),
        PlaidError("API_ERROR", "INTERNAL_SERVER_ERROR"),
    ]
    result = run(factory, plaid, item_id)
    assert result.error == "INTERNAL_SERVER_ERROR"
    assert set(txns(factory)) == {"t1"}  # t2 not half-applied
    it = item(factory, item_id)
    assert (
        it.transactions_cursor == "c1"
        and it.status == "ok"
        and it.last_error == "INTERNAL_SERVER_ERROR"
    )


def test_login_required_marks_needs_attention_then_recovers(factory, plaid, item_id) -> None:  # type: ignore[no-untyped-def]
    plaid.pages = [PlaidError("ITEM_ERROR", "ITEM_LOGIN_REQUIRED")]
    result = run(factory, plaid, item_id)
    assert result.error == "ITEM_LOGIN_REQUIRED"
    assert item(factory, item_id).status == "needs_attention"
    plaid.pages = [SyncPage(next_cursor="c1")]
    assert run(factory, plaid, item_id).ok
    it = item(factory, item_id)
    assert it.status == "ok" and it.last_error is None


@pytest.mark.parametrize(
    "code",
    [
        "INVALID_CREDENTIALS",
        "ITEM_LOCKED",
        "USER_SETUP_REQUIRED",
        "NO_ACCOUNTS",
        "ACCESS_NOT_GRANTED",
        "PENDING_EXPIRATION",
        "ITEM_NOT_FOUND",
    ],
)
def test_errors_that_need_the_owner_mark_needs_attention(factory, plaid, item_id, code) -> None:  # type: ignore[no-untyped-def]
    plaid.pages = [PlaidError("ITEM_ERROR", code)]
    run(factory, plaid, item_id)
    it = item(factory, item_id)
    assert (it.status, it.last_error) == ("needs_attention", code)


@pytest.mark.parametrize(
    "code", ["INSTITUTION_DOWN", "INSTITUTION_NOT_RESPONDING", "RATE_LIMIT_EXCEEDED"]
)
def test_temporary_errors_keep_the_item_ok_and_clear_on_success(  # type: ignore[no-untyped-def]
    factory, plaid, item_id, code
) -> None:
    plaid.pages = [SyncPage(next_cursor="c1")]
    run(factory, plaid, item_id)
    synced = item(factory, item_id).last_synced_at
    plaid.pages = [PlaidError("INSTITUTION_ERROR", code)]
    run(factory, plaid, item_id)
    it = item(factory, item_id)
    assert (it.status, it.last_error, it.last_synced_at) == ("ok", code, synced)
    plaid.pages = [SyncPage(next_cursor="c2")]
    run(factory, plaid, item_id)
    assert item(factory, item_id).last_error is None


@pytest.mark.parametrize("code", ["TIMEOUT", "CONNECTION"])
def test_network_failure_keeps_the_item_ok_and_the_cursor(  # type: ignore[no-untyped-def]
    factory, plaid, item_id, code
) -> None:
    plaid.pages = [SyncPage(added=[ptxn("t1", 4.5)], next_cursor="c1")]
    run(factory, plaid, item_id)
    plaid.pages = [PlaidError("NETWORK_ERROR", code)]
    result = run(factory, plaid, item_id)
    it = item(factory, item_id)
    assert result.error == code
    assert (it.status, it.last_error, it.transactions_cursor) == ("ok", code, "c1")
    plaid.pages = [SyncPage(next_cursor="c2")]
    assert run(factory, plaid, item_id).ok
    assert item(factory, item_id).last_error is None


def test_consent_expiry_recorded_from_item_get(factory, plaid, item_id) -> None:  # type: ignore[no-untyped-def]
    plaid.consent_expiration_time = "2027-05-01T00:00:00Z"
    plaid.pages = [SyncPage(next_cursor="c1")]
    assert run(factory, plaid, item_id).ok
    assert item(factory, item_id).consent_expires_at == dt.datetime(2027, 5, 1, tzinfo=dt.UTC)


def test_item_get_failure_never_fails_the_sync(factory, plaid, item_id) -> None:  # type: ignore[no-untyped-def]
    plaid.item_error = PlaidError("API_ERROR", "INTERNAL_SERVER_ERROR")
    plaid.pages = [SyncPage(added=[ptxn("t1", 4.5)], next_cursor="c1")]
    result = run(factory, plaid, item_id)
    assert result.ok and "t1" in txns(factory)
    assert item(factory, item_id).status == "ok"


def test_missing_token_marks_needs_attention(factory, plaid, item_id) -> None:  # type: ignore[no-untyped-def]
    secrets.delete_access_token(item_id, ENV)
    result = run(factory, plaid, item_id)
    assert result.error == "TOKEN_MISSING"
    assert item(factory, item_id).status == "needs_attention"
    assert "sync_transactions" not in plaid.calls


def test_unexpected_error_is_recorded_then_raised(factory, plaid, item_id) -> None:  # type: ignore[no-untyped-def]
    bad = ptxn("t1", 1.0)
    bad["amount"] = "not-money"
    plaid.pages = [SyncPage(added=[bad], next_cursor="c1")]
    with pytest.raises(ValueError):
        run(factory, plaid, item_id)
    with factory() as s:
        (sr,) = s.scalars(select(SyncRun)).all()
    assert sr.error == "ValueError" and sr.finished_at is not None


def test_revoked_and_other_env_items_are_skipped(factory, plaid, item_id) -> None:  # type: ignore[no-untyped-def]
    with factory() as s:
        found = s.get(Item, item_id)
        assert found is not None
        found.status = "revoked"
        s.commit()
    assert run(factory, plaid, item_id).skipped
    assert worker.sync_all(factory, plaid, ENV) == []  # type: ignore[arg-type]
    assert plaid.calls.count("sync_transactions") == 0


def test_sync_runs_record_counts(factory, plaid, item_id) -> None:  # type: ignore[no-untyped-def]
    plaid.pages = [SyncPage(added=[ptxn("t1", 1.0)], next_cursor="c1")]
    run(factory, plaid, item_id)
    with factory() as s:
        (sr,) = s.scalars(select(SyncRun)).all()
    assert (sr.added, sr.modified, sr.removed, sr.error) == (1, 0, 0, None)
    assert sr.finished_at is not None and sr.finished_at >= sr.started_at


# ---------------------------------------------------------------- balances


def test_balances_upserted_once_per_day(factory, plaid, item_id) -> None:  # type: ignore[no-untyped-def]
    plaid.balances = {
        "acc_chk": {"current": 1500.25, "available": 1400.0},
        "acc_cc": {"current": 320.10, "limit": 5000},
    }
    assert run(factory, plaid, item_id).snapshots == 2
    plaid.balances["acc_chk"] = {"current": 1490.0, "available": 1390.0}
    run(factory, plaid, item_id)
    with factory() as s:
        snaps = {(sn.account_id, sn.date): sn for sn in s.scalars(select(BalanceSnapshot))}
        accts = {a.plaid_account_id: a.id for a in s.scalars(select(Account))}
    assert len(snaps) == 2
    assert snaps[(accts["acc_chk"], DAY)].current_cents == 149_000
    assert snaps[(accts["acc_cc"], DAY)].limit_cents == 500_000


def test_balance_error_does_not_undo_transactions(factory, plaid, item_id) -> None:  # type: ignore[no-untyped-def]
    plaid.balance_error = PlaidError("ITEM_ERROR", "PRODUCT_NOT_READY")
    plaid.pages = [SyncPage(added=[ptxn("t1", 1.0)], next_cursor="c1")]
    result = run(factory, plaid, item_id)
    assert result.error is None and result.balance_error == "BALANCE:PRODUCT_NOT_READY"
    assert set(txns(factory)) == {"t1"}
    assert item(factory, item_id).transactions_cursor == "c1"


def test_no_balances_flag(factory, plaid, item_id) -> None:  # type: ignore[no-untyped-def]
    result = run(factory, plaid, item_id, balances=False)
    assert result.snapshots == 0


def test_sync_all_isolates_failures(
    factory, plaid, item_id, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    calls: list[int] = []

    def flaky(_f: object, _p: object, _e: object, iid: int, **_k: object) -> worker.SyncResult:
        calls.append(iid)
        raise RuntimeError("boom")

    monkeypatch.setattr(worker, "sync_item", flaky)
    results = worker.sync_all(factory, plaid, ENV)  # type: ignore[arg-type]
    assert calls == [item_id] and results[0].error == "UNEXPECTED"
