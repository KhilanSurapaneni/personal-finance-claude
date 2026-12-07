"""Apple Card CSV import: parsing, idempotent re-import, ledger behavior, CSV-item isolation.

All rows here are made up; none come from the owner's export.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from common.config import PlaidEnv
from db import session as db_session
from db.migrate import ensure_views
from db.models import Account, BalanceSnapshot, Item, Transaction, TransferLink
from db.queries import status
from sync import apple_card_csv as apple
from sync import cli
from sync.linking import items_used
from sync.rules.ledger import apply_ledger_rules
from sync.worker import sync_all
from tests import factories as f

HEADER = [*apple.REQUIRED, "Purchased By"]
NOW = dt.datetime(2026, 12, 4, 17, 0, tzinfo=dt.UTC)

# Transaction Date, Clearing Date, Description, Merchant, Category, Type, Amount
BASE = [
    (
        "11/03/2026",
        "11/04/2026",
        "BLUE BOTTLE COFFEE 123 MAIN ST",
        "Blue Bottle",
        "Restaurants",
        "Purchase",
        "6.50",
    ),
    (
        "11/03/2026",
        "11/04/2026",
        "BLUE BOTTLE COFFEE 123 MAIN ST",
        "Blue Bottle",
        "Restaurants",
        "Purchase",
        "6.50",
    ),  # same coffee twice that day: two real rows
    (
        "11/10/2026",
        "11/11/2026",
        "UNITED AIRLINES 0162",
        "United Airlines",
        "Airlines",
        "Purchase",
        "312.40",
    ),
    ("11/12/2026", "11/13/2026", "UNIQLO USA LLC RETURN", "Uniqlo", "Credit", "Credit", "-29.90"),
    (
        "11/13/2026",
        "11/13/2026",
        "DAILY CASH ADJUSTMENT",
        "Daily Cash Adjustment",
        "Debit",
        "Debit",
        "0.60",
    ),
    (
        "11/30/2026",
        "11/30/2026",
        "ACH DEPOSIT INTERNET TRANSFER FROM ACCOUNT ENDING IN 0000",
        "Ach Deposit Internet Transfer",
        "Payment",
        "Payment",
        "-200.00",
    ),
]


def write_csv(path: Path, rows: list[tuple[str, ...]], header: list[str] | None = None) -> Path:
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(header or HEADER)
        for r in rows:
            w.writerow([*r, "Alex Example"])
    return path


def records(rows: list[tuple[str, ...]]) -> list[dict[str, str]]:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(HEADER)
    for r in rows:
        w.writerow([*r, "Alex Example"])
    buf.seek(0)
    return list(csv.DictReader(buf))


def do_import(session: Session, rows: list[tuple[str, ...]], **kw: object) -> apple.ImportResult:
    result = apple.import_rows(
        session, apple.parse_rows(records(rows)), env=PlaidEnv.SANDBOX, now=NOW, **kw
    )
    apply_ledger_rules(session, categories=False)
    session.flush()
    return result


def card_txns(session: Session) -> list[Transaction]:
    return list(
        session.scalars(
            select(Transaction)
            .join(Account)
            .where(Account.plaid_account_id == apple.ACCOUNT_ID)
            .order_by(Transaction.authorized_date, Transaction.id)
        )
    )


# --- parsing ----------------------------------------------------------------------


def test_parse_maps_types_categories_dates_and_signs() -> None:
    rows = apple.parse_rows(records(BASE))
    coffee, coffee2, flight, refund, cash_adj, payment = rows
    assert (coffee.authorized_date, coffee.date) == (dt.date(2026, 11, 3), dt.date(2026, 11, 4))
    assert coffee.amount_cents == 650 and coffee.pfc_primary == "FOOD_AND_DRINK"
    assert coffee.txn_id != coffee2.txn_id  # identical rows stay distinct
    assert flight.pfc_detailed == "TRAVEL_FLIGHTS"
    assert refund.amount_cents == -2990 and refund.pfc_primary is None
    assert cash_adj.amount_cents == 60
    assert payment.amount_cents == -20000
    assert payment.pfc_detailed == "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"


def test_ids_are_stable_across_parses() -> None:
    assert [r.txn_id for r in apple.parse_rows(records(BASE))] == [
        r.txn_id for r in apple.parse_rows(records(BASE))
    ]


def test_purchaser_name_is_never_kept(session: Session) -> None:
    do_import(session, BASE)
    stored = " ".join(f"{t.raw_name} {t.merchant_name}" for t in card_txns(session))
    assert "Alex Example" not in stored


def test_wrong_file_is_rejected(tmp_path: Path) -> None:
    path = write_csv(tmp_path / "x.csv", [], header=["Date", "Description", "Amount"])
    with pytest.raises(apple.CsvFormatError, match="missing column"):
        apple.read_file(path)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [(0, "2026-11-03", "MM/DD/YYYY"), (6, "six", "bad amount"), (5, "Gift", "unknown Type")],
)
def test_bad_rows_name_the_line(field: int, value: str, message: str) -> None:
    bad = list(BASE[2])
    bad[field] = value
    with pytest.raises(apple.CsvFormatError, match=f"line 3: .*{message}|line 3: {message}"):
        apple.parse_rows(records([BASE[0], tuple(bad)]))


# --- import -----------------------------------------------------------------------


def test_first_import_creates_a_csv_item_and_credit_account(session: Session) -> None:
    result = do_import(session, BASE)
    assert (result.added, result.updated, result.removed) == (6, 0, 0)
    acct = session.scalar(select(Account).where(Account.plaid_account_id == apple.ACCOUNT_ID))
    assert acct is not None and acct.type == "credit" and acct.name == "Apple Card"
    item = session.get_one(Item, acct.item_id)
    assert item.source == "csv" and item.last_synced_at is not None


def test_reimport_same_file_changes_nothing(session: Session) -> None:
    do_import(session, BASE)
    again = do_import(session, BASE)
    assert (again.added, again.updated, again.removed, again.unchanged) == (0, 0, 0, 6)
    assert len(card_txns(session)) == 6


def test_newer_overlapping_export_adds_and_removes_only_inside_its_dates(
    session: Session,
) -> None:
    do_import(session, BASE)
    newer = [
        BASE[2],  # flight kept
        # the refund (11/12) is gone from the newer export -> removed
        BASE[4],
        BASE[5],
        (
            "12/01/2026",
            "12/02/2026",
            "TRADER JOE S #123",
            "Trader Joe's",
            "Grocery",
            "Purchase",
            "41.18",
        ),
    ]
    result = do_import(session, newer)
    assert (result.added, result.removed, result.unchanged) == (1, 1, 3)
    live = [t for t in card_txns(session) if t.removed_at is None]
    # Coffees (11/03) predate the new file's range, so they stay.
    assert sorted(t.amount_cents for t in live) == [-20000, 60, 650, 650, 4118, 31240]


def test_balance_snapshot_is_optional(session: Session) -> None:
    do_import(session, BASE, balance_cents=31240, today=dt.date(2026, 12, 4))
    (snap,) = session.scalars(select(BalanceSnapshot)).all()
    assert snap.current_cents == 31240 and snap.date == dt.date(2026, 12, 4)


# --- ledger behavior --------------------------------------------------------------


def test_payment_pairs_with_the_checking_debit(session: Session) -> None:
    checking = f.account(session)
    debit = f.txn(
        session,
        checking,
        20000,
        "2026-11-30",
        merchant=None,
        raw_name="APPLECARD GSBANK PAYMENT",
        plaid_pfc_primary="LOAN_PAYMENTS",
        plaid_pfc_detailed="LOAN_PAYMENTS_CREDIT_CARD_PAYMENT",
    )
    do_import(session, BASE)
    link = session.scalar(select(TransferLink).where(TransferLink.out_txn_id == debit.id))
    assert link is not None and link.rule == "card_payment"
    assert debit.kind == "transfer"


def test_kinds_without_a_bank_side(session: Session) -> None:
    do_import(session, BASE)
    kinds = [t.kind for t in card_txns(session)]
    # coffee, coffee, flight, refund, Daily Cash adjustment, payment (one-sided)
    assert kinds == ["spend", "spend", "spend", "refund", "spend", "transfer"]


# --- a CSV item is not a Plaid Item -------------------------------------------------


def test_csv_item_uses_no_plaid_slot_and_is_never_synced(session: Session) -> None:
    f.account(session)  # one Plaid Item
    do_import(session, BASE)
    session.commit()
    assert items_used(session, PlaidEnv.SANDBOX) == 1
    factory = db_session.make_session_factory(session.get_bind())  # type: ignore[arg-type]

    class NoPlaid:
        def __getattr__(self, name: str) -> object:
            raise AssertionError(f"Plaid called for {name}")

    results = sync_all(factory, NoPlaid(), PlaidEnv.SANDBOX, balances=False)  # type: ignore[arg-type]
    csv_item = session.scalar(select(Item).where(Item.source == "csv"))
    assert csv_item is not None and csv_item.id not in {r.item_id for r in results}


def test_freshness_ignores_csv_but_notes_how_far_it_goes(
    session: Session, migrated_url: str
) -> None:
    ensure_views(migrated_url)
    bank = session.get_one(Item, f.account(session).item_id)
    bank.last_synced_at = NOW - dt.timedelta(hours=1)
    do_import(session, BASE)
    csv_item = session.scalar(select(Item).where(Item.source == "csv"))
    assert csv_item is not None
    csv_item.last_synced_at = NOW - dt.timedelta(days=30)  # imported a month ago
    session.commit()
    assert status.as_of(status.item_health(session)) == NOW - dt.timedelta(hours=1)
    notes = status.data_quality(session, NOW)
    assert any("Apple Card is imported from a CSV file" in n and "2026-11-30" in n for n in notes)
    assert not any("Apple Card last synced" in n for n in notes)


# --- CLI --------------------------------------------------------------------------


@pytest.fixture
def cli_db(migrated_url: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    monkeypatch.setenv("DATABASE_URL", migrated_url)
    db_session.get_engine.cache_clear()
    yield migrated_url
    db_session.get_engine.cache_clear()


def test_cli_dry_run_saves_nothing_then_import_does(
    cli_db: str, tmp_path: Path, session: Session
) -> None:
    path = write_csv(tmp_path / "apple.csv", BASE)
    dry = CliRunner().invoke(cli.app, ["import-apple-card", str(path), "--dry-run"])
    assert dry.exit_code == 0, dry.output
    assert "Would import 6 rows" in dry.output and "Dry run" in dry.output
    assert card_txns(session) == []
    real = CliRunner().invoke(cli.app, ["import-apple-card", str(path), "--balance", "312.40"])
    assert real.exit_code == 0, real.output
    assert "+6 new" in real.output and "Invariants OK" in real.output
    session.expire_all()
    assert len(card_txns(session)) == 6


def test_cli_rejects_a_non_apple_file(cli_db: str, tmp_path: Path) -> None:
    path = write_csv(tmp_path / "bank.csv", [], header=["Date", "Amount"])
    result = CliRunner().invoke(cli.app, ["import-apple-card", str(path)])
    assert result.exit_code == 1 and "missing column" in result.output
