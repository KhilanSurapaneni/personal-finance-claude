"""Behavioral tests for the read-side views in db/views.sql."""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from db.views import view_names, view_statements
from tests import factories as f


def rows(session: Session, sql: str, **params: Any) -> list[dict[str, Any]]:
    session.flush()
    return [dict(r._mapping) for r in session.execute(text(sql), params)]


# ---------------------------------------------------------------- views.sql parsing


def test_views_sql_parses_into_create_view_statements() -> None:
    stmts = view_statements()
    assert len(stmts) == len(view_names())
    assert all(s.upper().startswith("CREATE VIEW") for s in stmts)
    assert view_names()[:2] == ["v_ledger_all", "v_ledger"]


def test_views_sql_avoids_sqlite_only_and_now_functions() -> None:
    body = "\n".join(view_statements()).lower()
    for banned in ("julianday", "strftime", "date('now')", "datetime('now')", "current_date"):
        assert banned not in body


# ---------------------------------------------------------------- v_ledger


def test_ledger_hides_removed_and_superseded_pending(session: Session) -> None:
    acct = f.account(session)
    f.txn(session, acct, 500, "2026-11-01", merchant="Kept")
    f.txn(
        session, acct, 700, "2026-11-01", merchant="Removed", removed_at=f.dt.datetime.now(f.dt.UTC)
    )
    f.txn(
        session,
        acct,
        900,
        "2026-11-02",
        merchant="Pending old",
        pending=True,
        plaid_transaction_id="pend_1",
    )
    f.txn(session, acct, 950, "2026-11-03", merchant="Posted", pending_transaction_id="pend_1")
    f.txn(session, acct, 300, "2026-11-04", merchant="Still pending", pending=True)

    got = {r["merchant_name"] for r in rows(session, "SELECT merchant_name FROM v_ledger")}
    assert got == {"Kept", "Posted", "Still pending"}


def test_pending_shown_again_if_posted_row_removed(session: Session) -> None:
    acct = f.account(session)
    f.txn(
        session,
        acct,
        900,
        "2026-11-02",
        merchant="Pending",
        pending=True,
        plaid_transaction_id="pend_2",
    )
    f.txn(
        session,
        acct,
        950,
        "2026-11-03",
        merchant="Posted",
        pending_transaction_id="pend_2",
        removed_at=f.dt.datetime.now(f.dt.UTC),
    )
    got = {r["merchant_name"] for r in rows(session, "SELECT merchant_name FROM v_ledger")}
    assert got == {"Pending"}


def test_ledger_excludes_transfers_but_ledger_all_keeps_them(session: Session) -> None:
    acct = f.account(session)
    f.txn(session, acct, 500, "2026-11-01", merchant="Lunch", kind="spend")
    f.txn(session, acct, 2000, "2026-11-01", merchant="CHASE CREDIT CRD", kind="transfer")
    f.txn(session, acct, 1000, "2026-11-01", merchant="FIDELITY", kind="investment")

    ledger = {r["merchant_name"] for r in rows(session, "SELECT merchant_name FROM v_ledger")}
    every = {r["merchant_name"] for r in rows(session, "SELECT merchant_name FROM v_ledger_all")}
    assert ledger == {"Lunch", "FIDELITY"}
    assert every == {"Lunch", "FIDELITY", "CHASE CREDIT CRD"}


def test_ledger_hides_hidden_accounts(session: Session) -> None:
    acct = f.account(session, is_hidden=True)
    f.txn(session, acct, 500, "2026-11-01")
    assert rows(session, "SELECT * FROM v_ledger") == []


def test_unclassified_rows_default_and_are_flagged(session: Session) -> None:
    acct = f.account(session)
    f.txn(session, acct, 500, "2026-11-01")
    (r,) = rows(session, "SELECT kind, bucket, is_unclassified FROM v_ledger")
    assert (r["kind"], r["bucket"], bool(r["is_unclassified"])) == (
        "spend",
        "Everything else",
        True,
    )


def test_ledger_exposes_transfer_link_fields(session: Session) -> None:
    acct = f.account(session)
    out = f.txn(session, acct, 2000, "2026-11-01", kind="transfer")
    session.execute(
        text(
            "INSERT INTO transfer_links (out_txn_id, rule, confidence, confirmed, created_at,"
            " updated_at) VALUES (:o, 'unmatched_pfc', 'low', 0, '', '')"
        ),
        {"o": out.id},
    )
    (r,) = rows(
        session, "SELECT transfer_rule, transfer_confidence, transfer_confirmed FROM v_ledger_all"
    )
    assert (r["transfer_rule"], r["transfer_confidence"], r["transfer_confirmed"]) == (
        "unmatched_pfc",
        "low",
        0,
    )


# ---------------------------------------------------------------- v_monthly_cash_flow


def test_monthly_cash_flow_totals(session: Session) -> None:
    acct = f.account(session)
    f.txn(
        session,
        acct,
        -500_000,
        "2026-10-15",
        merchant="ACME PAYROLL",
        kind="income",
        bucket="Income",
    )
    f.txn(session, acct, 120_000, "2026-10-01", merchant="Landlord", kind="spend", bucket="Rent")
    f.txn(session, acct, 4_000, "2026-10-03", kind="spend")
    f.txn(session, acct, -1_000, "2026-10-09", kind="refund")
    f.txn(session, acct, 50_000, "2026-10-20", kind="transfer", bucket="Transfers")
    f.txn(session, acct, 2_500, "2026-11-02", kind="spend")

    got = {(r["month"], r["bucket"]): r for r in rows(session, "SELECT * FROM v_monthly_cash_flow")}
    assert set(got) == {
        ("2026-10", "Income"),
        ("2026-10", "Rent"),
        ("2026-10", "Everything else"),
        ("2026-11", "Everything else"),
    }
    assert got[("2026-10", "Income")]["income_cents"] == 500_000
    assert got[("2026-10", "Rent")]["spend_cents"] == 120_000
    assert got[("2026-10", "Everything else")]["spend_cents"] == 3_000  # refund nets
    assert got[("2026-11", "Everything else")]["spend_cents"] == 2_500


# ---------------------------------------------------------------- v_net_worth_daily


def test_net_worth_carries_forward_and_subtracts_credit(session: Session) -> None:
    checking = f.account(session, type="depository")
    card = f.account(session, type="credit", name="Card")
    f.snapshot(session, checking, "2026-11-01", 1_000_000)
    f.snapshot(session, card, "2026-11-01", 200_000)
    f.snapshot(session, checking, "2026-11-02", 900_000)  # card not synced on the 2nd

    got = {r["date"]: r for r in rows(session, "SELECT * FROM v_net_worth_daily ORDER BY date")}
    assert got["2026-11-01"]["net_worth_cents"] == 800_000
    assert got["2026-11-02"]["cash_cents"] == 900_000
    assert got["2026-11-02"]["owed_cents"] == 200_000  # carried forward
    assert got["2026-11-02"]["net_worth_cents"] == 700_000
    assert got["2026-11-02"]["account_count"] == 2


def test_net_worth_ignores_future_snapshots_for_past_dates(session: Session) -> None:
    checking = f.account(session)
    late = f.account(session, name="Opened later")
    f.snapshot(session, checking, "2026-11-01", 100)
    f.snapshot(session, late, "2026-11-05", 50)
    got = {r["date"]: r for r in rows(session, "SELECT * FROM v_net_worth_daily")}
    assert got["2026-11-01"]["net_worth_cents"] == 100
    assert got["2026-11-05"]["net_worth_cents"] == 150


# ---------------------------------------------------------------- v_recurring


def test_recurring_detects_steady_monthly_charge(session: Session) -> None:
    card = f.account(session, type="credit")
    for on in ("2026-08-14", "2026-09-14", "2026-10-14", "2026-11-14"):
        f.txn(session, card, 1_549, on, merchant="Netflix", kind="spend")
    (r,) = rows(session, "SELECT * FROM v_recurring")
    assert r["merchant_display"] == "Netflix"
    assert r["distinct_months"] == 4
    assert r["avg_cents"] == 1_549
    assert r["last_date"] == "2026-11-14"


def test_recurring_ignores_variable_amounts_and_too_few_months(session: Session) -> None:
    card = f.account(session, type="credit")
    for on, amt in (("2026-08-02", 4_000), ("2026-09-03", 9_500), ("2026-10-01", 2_200)):
        f.txn(session, card, amt, on, merchant="Grocer", kind="spend")
    for on in ("2026-10-05", "2026-11-05"):
        f.txn(session, card, 999, on, merchant="NewApp", kind="spend")
    assert rows(session, "SELECT * FROM v_recurring") == []


def test_recurring_tolerates_small_price_change(session: Session) -> None:
    card = f.account(session, type="credit")
    for on, amt in (("2026-08-01", 1_000), ("2026-09-01", 1_000), ("2026-10-01", 1_080)):
        f.txn(session, card, amt, on, merchant="Spotify", kind="spend")
    (r,) = rows(session, "SELECT * FROM v_recurring")
    assert r["avg_cents"] == 1_027


def test_view_drift_detected_and_rebuilt(migrated_url: str) -> None:
    from db.migrate import check_views, ensure_views
    from db.session import make_engine

    assert check_views(migrated_url) and not ensure_views(migrated_url)
    engine = make_engine(migrated_url)
    with engine.begin() as conn:  # simulate a database built from an older views.sql
        conn.exec_driver_sql("DROP VIEW v_recurring")
        conn.exec_driver_sql("CREATE VIEW v_recurring AS SELECT 1 AS old")
    engine.dispose()
    assert not check_views(migrated_url)
    assert ensure_views(migrated_url)
    assert check_views(migrated_url)
