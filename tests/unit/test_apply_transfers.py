"""Applying transfer rules to the database: idempotency, healing, invariants, sync hook."""

from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from common.config import PlaidEnv
from db.models import Account, Transaction, TransferLink
from db.session import make_session_factory
from sync import worker
from sync.linking import register_linked_item
from sync.plaid_client import SyncPage
from sync.rules.apply_transfers import apply_transfer_rules, check_invariants
from sync.rules.ledger import apply_ledger_rules, ledger_hook
from tests import factories as f
from tests.fakes import FakePlaid, ptxn


@pytest.fixture
def accts(session: Session) -> dict[str, Account]:
    chk = f.account(session, type="depository", name="Checking")
    card = f.account(session, type="credit", name="Card")
    return {"chk": chk, "card": card}


def card_payment(
    session: Session, accts: dict[str, Account], cents: int = 125_000
) -> tuple[Transaction, Transaction]:
    out = f.txn(
        session,
        accts["chk"],
        cents,
        "2026-11-01",
        merchant=None,
        raw_name="CHASE CREDIT CRD AUTOPAY PPD ID: 4760039224",
    )
    inn = f.txn(
        session,
        accts["card"],
        -cents,
        "2026-11-03",
        merchant=None,
        raw_name="AUTOMATIC PAYMENT - THANK YOU",
    )
    return out, inn


def links(session: Session) -> list[TransferLink]:
    return list(session.scalars(select(TransferLink)))


def test_apply_links_both_sides_and_sets_kind_bucket(
    session: Session, accts: dict[str, Account]
) -> None:
    out, inn = card_payment(session, accts)
    coffee = f.txn(session, accts["card"], 450, "2026-11-02", merchant="Blue Bottle")
    summary = apply_transfer_rules(session)
    session.commit()
    (link,) = links(session)
    assert (link.out_txn_id, link.in_txn_id, link.rule, link.confirmed) == (
        out.id,
        inn.id,
        "card_payment",
        True,
    )
    assert (out.kind, out.bucket, inn.kind, inn.bucket) == (
        "transfer",
        "Transfers",
        "transfer",
        "Transfers",
    )
    assert coffee.kind is None  # categories' job, not ours
    assert summary.created == 1 and summary.links_by_rule == {"card_payment": 1}


def test_second_run_changes_nothing(session: Session, accts: dict[str, Account]) -> None:
    card_payment(session, accts)
    apply_transfer_rules(session)
    session.commit()
    first_ids = [link.id for link in links(session)]
    again = apply_transfer_rules(session)
    session.commit()
    assert (again.created, again.deleted, again.reclassified, again.released) == (0, 0, 0, 0)
    assert [link.id for link in links(session)] == first_ids


def test_modified_amount_breaks_link_and_releases_kinds(
    session: Session, accts: dict[str, Account]
) -> None:
    out, inn = card_payment(session, accts)
    apply_transfer_rules(session)
    session.commit()
    inn.amount_cents = -100_000  # Plaid corrected one side
    summary = apply_transfer_rules(session)
    session.commit()
    # The pair breaks; the card side alone is still a bill payment (one-sided).
    (link,) = links(session)
    assert (link.rule, link.out_txn_id, link.in_txn_id) == ("card_payment_one_sided", inn.id, None)
    assert summary.deleted == 1 and summary.released == 1
    assert (out.kind, out.bucket, inn.kind) == (None, None, "transfer")


def test_removed_side_drops_link(session: Session, accts: dict[str, Account]) -> None:
    out, inn = card_payment(session, accts)
    apply_transfer_rules(session)
    session.commit()
    inn.removed_at = dt.datetime.now(dt.UTC)
    apply_transfer_rules(session)
    session.commit()
    assert links(session) == [] and out.kind is None


def test_superseded_pending_row_is_ignored(session: Session, accts: dict[str, Account]) -> None:
    pending = f.txn(
        session,
        accts["chk"],
        125_000,
        "2026-11-01",
        merchant=None,
        pending=True,
        plaid_transaction_id="pend_1",
        raw_name="CHASE CREDIT CRD AUTOPAY",
    )
    posted = f.txn(
        session,
        accts["chk"],
        125_000,
        "2026-11-02",
        merchant=None,
        pending_transaction_id="pend_1",
        raw_name="CHASE CREDIT CRD AUTOPAY",
    )
    inn = f.txn(
        session,
        accts["card"],
        -125_000,
        "2026-11-03",
        merchant=None,
        raw_name="AUTOMATIC PAYMENT - THANK YOU",
    )
    apply_transfer_rules(session)
    session.commit()
    (link,) = links(session)
    assert (link.out_txn_id, link.in_txn_id) == (posted.id, inn.id)
    assert pending.kind is None


def test_manual_links_are_preserved_and_not_rematched(
    session: Session, accts: dict[str, Account]
) -> None:
    out, inn = card_payment(session, accts)
    session.add(
        TransferLink(
            out_txn_id=out.id, in_txn_id=None, rule="manual", confidence="high", confirmed=True
        )
    )
    session.flush()
    apply_transfer_rules(session)
    session.commit()
    manual, card_side = links(session)
    assert manual.rule == "manual" and manual.in_txn_id is None
    assert card_side.rule == "card_payment_one_sided" and card_side.out_txn_id == inn.id
    assert out.kind == "transfer" and inn.kind == "transfer"


def test_unpaired_transfer_labels_become_income_and_spend(
    session: Session, accts: dict[str, Account]
) -> None:
    zelle_out = f.txn(
        session,
        accts["chk"],
        6_000,
        "2026-11-05",
        merchant=None,
        raw_name="ZELLE TO JORDAN",
        plaid_pfc_primary="TRANSFER_OUT",
        plaid_pfc_detailed="TRANSFER_OUT_ACCOUNT_TRANSFER",
    )
    wire_in = f.txn(
        session,
        accts["chk"],
        -1_212_345,
        "2026-11-06",
        merchant=None,
        raw_name="Wire Deposit",
        plaid_pfc_primary="TRANSFER_IN",
        plaid_pfc_detailed="TRANSFER_IN_WIRE",
    )
    summary = apply_ledger_rules(session)
    session.commit()
    assert links(session) == [] and summary.transfers.unconfirmed == 0
    assert (zelle_out.kind, wire_in.kind) == ("spend", "income")


def test_transfers_leave_spend_totals(session: Session, accts: dict[str, Account]) -> None:
    card_payment(session, accts)
    f.txn(session, accts["card"], 125_000, "2026-11-02", merchant="Delta", kind="spend")
    apply_transfer_rules(session)
    session.commit()
    (spend,) = session.execute(text("SELECT SUM(spend_cents) FROM v_monthly_cash_flow")).one()
    assert spend == 125_000  # the flight, not flight + card payment


def test_invariants_pass_after_apply_and_catch_corruption(
    session: Session, accts: dict[str, Account]
) -> None:
    _out, inn = card_payment(session, accts)
    apply_transfer_rules(session)
    session.commit()
    assert check_invariants(session) == []
    inn.amount_cents = -1
    inn.kind = "spend"
    session.flush()
    problems = check_invariants(session)
    assert any("opposite and equal" in p for p in problems)
    assert any("kind=spend" in p for p in problems)


def test_sync_hook_links_transfers_during_sync(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(worker, "today_local", lambda: dt.date(2026, 11, 30))
    factory = make_session_factory(engine)
    plaid = FakePlaid()
    with factory() as s:
        item_id = register_linked_item(s, plaid, PlaidEnv.SANDBOX, "public-sandbox-x").item_id  # type: ignore[arg-type]
    plaid.pages = [
        SyncPage(
            added=[
                ptxn("out1", 300.0, "2026-11-01", account_id="acc_chk", merchant=None, pfc=None),
                ptxn("in1", -300.0, "2026-11-02", account_id="acc_cc", merchant=None, pfc=None),
                ptxn("cof", 4.5, "2026-11-02", account_id="acc_cc"),
            ],
            next_cursor="c1",
        )
    ]
    plaid.pages[0].added[0]["original_description"] = "CHASE CREDIT CRD AUTOPAY"
    plaid.pages[0].added[1]["original_description"] = "AUTOMATIC PAYMENT - THANK YOU"
    result = worker.sync_item(factory, plaid, PlaidEnv.SANDBOX, item_id, hooks=[ledger_hook])  # type: ignore[arg-type]
    assert result.ok
    with factory() as s:
        kinds = dict(s.execute(select(Transaction.plaid_transaction_id, Transaction.kind)).all())
        assert len(links(s)) == 1
    assert kinds == {"out1": "transfer", "in1": "transfer", "cof": "spend"}
