"""Schema, migration and constraint tests."""

from __future__ import annotations

import re

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Engine, inspect, select, text
from sqlalchemy.exc import IntegrityError, OperationalError, StatementError
from sqlalchemy.orm import Session

from db.models import BalanceSnapshot, Base, Transaction
from db.session import make_engine
from db.views import view_names
from tests import factories as f
from tests.conftest import alembic_config

PHASE1_TABLES = {
    "institutions",
    "items",
    "accounts",
    "transactions",
    "transfer_links",
    "category_rules",
    "balance_snapshots",
    "sync_runs",
}


def test_upgrade_creates_tables_and_views(engine: Engine) -> None:
    insp = inspect(engine)
    assert set(insp.get_table_names()) >= PHASE1_TABLES
    assert set(view_names()) == set(insp.get_view_names())


def test_models_match_migrations(engine: Engine) -> None:
    """Autogenerate must find no diff: models and migrations never drift."""
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []


def test_downgrade_and_reupgrade(migrated_url: str) -> None:
    cfg = alembic_config(migrated_url)
    command.downgrade(cfg, "base")
    eng = make_engine(migrated_url)
    insp = inspect(eng)
    assert not (PHASE1_TABLES & set(insp.get_table_names()))
    assert insp.get_view_names() == []
    eng.dispose()
    command.upgrade(cfg, "head")
    eng = make_engine(migrated_url)
    assert set(view_names()) == set(inspect(eng).get_view_names())
    eng.dispose()


def test_no_secret_columns_anywhere() -> None:
    """Access tokens and secrets must never have a column (CLAUDE.md §7.1)."""
    pattern = re.compile(r"token|secret|password|access|routing|account_number")
    offenders = [
        f"{t.name}.{c.name}"
        for t in Base.metadata.tables.values()
        for c in t.columns
        if pattern.search(c.name)
    ]
    assert offenders == []


def test_wal_and_foreign_keys_enabled(engine: Engine) -> None:
    with engine.connect() as conn:
        assert conn.execute(text("PRAGMA journal_mode")).scalar() == "wal"
        assert conn.execute(text("PRAGMA foreign_keys")).scalar() == 1


def test_round_trip_keeps_integer_cents(session: Session) -> None:
    acct = f.account(session)
    f.txn(session, acct, 123_456_789_01, "2026-11-01", plaid_transaction_id="t1")
    session.commit()
    session.expunge_all()
    got = session.scalars(select(Transaction).where(Transaction.plaid_transaction_id == "t1")).one()
    assert got.amount_cents == 123_456_789_01
    assert isinstance(got.amount_cents, int)
    assert got.date.isoformat() == "2026-11-01"


def test_timestamps_come_back_utc_aware(session: Session) -> None:
    acct = f.account(session)
    t = f.txn(session, acct, 100, "2026-11-01")
    t.removed_at = f.dt.datetime(2026, 11, 2, 1, 0, tzinfo=f.dt.timezone(f.dt.timedelta(hours=-8)))
    session.commit()
    session.expunge_all()
    got = session.get(Transaction, t.id)
    assert got is not None
    assert got.created_at.tzinfo is not None
    assert got.removed_at == f.dt.datetime(2026, 11, 2, 9, 0, tzinfo=f.dt.UTC)


def test_naive_datetime_rejected(session: Session) -> None:
    acct = f.account(session)
    t = f.txn(session, acct, 100, "2026-11-01")
    t.removed_at = f.dt.datetime(2026, 11, 2, 1, 0)
    with pytest.raises(StatementError, match="naive datetime"):
        session.flush()


def test_duplicate_plaid_transaction_id_rejected(session: Session) -> None:
    acct = f.account(session)
    f.txn(session, acct, 100, "2026-11-01", plaid_transaction_id="dup")
    with pytest.raises(IntegrityError):
        f.txn(session, acct, 100, "2026-11-01", plaid_transaction_id="dup")


@pytest.mark.parametrize(
    ("field", "value"),
    [("kind", "shopping"), ("bucket", "Groceries")],
)
def test_enum_checks(session: Session, field: str, value: str) -> None:
    acct = f.account(session)
    with pytest.raises(IntegrityError):
        f.txn(session, acct, 100, "2026-11-01", **{field: value})


def test_mask_longer_than_four_rejected(session: Session) -> None:
    with pytest.raises(IntegrityError):
        f.account(session, mask="123456789")


def test_foreign_keys_enforced(session: Session) -> None:
    with pytest.raises(IntegrityError):
        session.add(
            Transaction(
                account_id=999,
                plaid_transaction_id="x",
                date=f.dt.date(2026, 1, 1),
                amount_cents=1,
            )
        )
        session.flush()


def test_one_snapshot_per_account_per_day(session: Session) -> None:
    acct = f.account(session)
    f.snapshot(session, acct, "2026-11-01", 100)
    session.add(BalanceSnapshot(account_id=acct.id, date=f.dt.date(2026, 11, 1)))
    with pytest.raises(IntegrityError):
        session.flush()


def test_transfer_link_sides_unique(session: Session) -> None:
    acct = f.account(session)
    a = f.txn(session, acct, 500, "2026-11-01")
    b = f.txn(session, acct, -500, "2026-11-01")
    session.execute(
        text(
            "INSERT INTO transfer_links (out_txn_id, in_txn_id, rule, confidence, confirmed,"
            " created_at, updated_at) VALUES (:o, :i, 'card_payment', 'high', 1, '', '')"
        ),
        {"o": a.id, "i": b.id},
    )
    with pytest.raises(IntegrityError):
        session.execute(
            text(
                "INSERT INTO transfer_links (out_txn_id, in_txn_id, rule, confidence, confirmed,"
                " created_at, updated_at) VALUES (:o, NULL, 'p2p', 'low', 0, '', '')"
            ),
            {"o": a.id},
        )


def test_read_only_engine_cannot_write(engine: Engine, migrated_url: str) -> None:
    # Make sure WAL side files exist the way they would with sync running.
    with engine.begin() as conn:
        conn.execute(text("SELECT 1"))
    ro = make_engine(migrated_url, read_only=True)
    with ro.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM transactions")).scalar() == 0
        with pytest.raises(OperationalError):
            conn.execute(
                text(
                    "INSERT INTO institutions (plaid_institution_id, name, created_at,"
                    " updated_at) VALUES ('x', 'x', '', '')"
                )
            )
    ro.dispose()


def test_read_only_engine_works_without_wal_side_files(migrated_url: str) -> None:
    """MCP must still read after the sync process has exited and checkpointed."""
    ro = make_engine(migrated_url, read_only=True)
    with ro.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM accounts")).scalar() == 0
    ro.dispose()


def test_read_only_engine_rejects_memory_db() -> None:
    with pytest.raises(ValueError, match="file-backed"):
        make_engine("sqlite://", read_only=True)


def test_plaid_env_migration_backfills_existing_items(db_url: str) -> None:
    cfg = alembic_config(db_url)
    command.upgrade(cfg, "2ebf85fee028")
    eng = make_engine(db_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO institutions (id, plaid_institution_id, name, created_at, updated_at)"
                " VALUES (1, 'ins_1', 'Bank', '', '')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO items (id, institution_id, plaid_item_id, status, products,"
                " created_at, updated_at) VALUES (1, 1, 'itm', 'ok', '[]', '', '')"
            )
        )
    eng.dispose()
    command.upgrade(cfg, "head")
    eng = make_engine(db_url)
    with eng.connect() as conn:
        assert conn.execute(text("SELECT plaid_env FROM items")).scalar() == "sandbox"
        with pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO items (institution_id, plaid_item_id, status, products,"
                    " created_at, updated_at) VALUES (1, 'itm2', 'ok', '[]', '', '')"
                )
            )
    eng.dispose()


def test_item_source_migration_keeps_existing_items(db_url: str) -> None:
    """Adding items.source must work on a real database (accounts already reference items)."""
    cfg = alembic_config(db_url)
    command.upgrade(cfg, "7c1d4e2a9b30")  # pragma: allowlist secret (Alembic revision id)
    eng = make_engine(db_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO institutions (id, plaid_institution_id, name, created_at, updated_at)"
                " VALUES (1, 'ins_1', 'Bank', '2026-01-01', '2026-01-01')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO items (id, institution_id, plaid_item_id, plaid_env, status, products,"
                " created_at, updated_at) VALUES (1, 1, 'item_1', 'production', 'ok', '[]',"
                " '2026-01-01', '2026-01-01')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO accounts (id, item_id, plaid_account_id, name, type, iso_currency,"
                " is_hidden, created_at, updated_at) VALUES (1, 1, 'acct_1', 'Checking',"
                " 'depository', 'USD', 0, '2026-01-01', '2026-01-01')"
            )
        )
    eng.dispose()
    command.upgrade(cfg, "head")
    eng = make_engine(db_url)
    with eng.begin() as conn:
        assert conn.execute(text("SELECT source FROM items")).scalar_one() == "plaid"
    with pytest.raises(IntegrityError), eng.begin() as conn:
        conn.execute(text("UPDATE items SET source = 'excel'"))
    eng.dispose()
