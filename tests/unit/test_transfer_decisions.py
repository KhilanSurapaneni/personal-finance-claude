"""Owner decisions about transfers and the review queue (Phase 5, chunk 34)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from db import session as db_session
from db import transfer_decisions as decide
from db.migrate import ensure_views
from db.models import Account, RulesRequest, Transaction, TransferExclusion, TransferLink
from db.queries.transfers import review_queue
from sync import cli
from sync.rules.apply_transfers import apply_transfer_rules, check_invariants
from sync.rules.ledger import run_requested
from tests import factories as f

NOW = dt.datetime(2026, 11, 10, 12, 0, tzinfo=dt.UTC)
TODAY = NOW.date()


@pytest.fixture
def accts(session: Session) -> dict[str, Account]:
    return {
        "chk": f.account(session, type="depository", name="Checking"),
        "sav": f.account(session, type="depository", name="Savings"),
        "card": f.account(session, type="credit", name="Card"),
        "brk": f.account(session, type="investment", name="Brokerage"),
    }


def card_payment(session: Session, a: dict[str, Account]) -> tuple[Transaction, Transaction]:
    out = f.txn(
        session, a["chk"], 125_000, "2026-11-01", merchant=None, raw_name="CARD AUTOPAY PPD"
    )
    inn = f.txn(
        session,
        a["card"],
        -125_000,
        "2026-11-03",
        merchant=None,
        raw_name="AUTOMATIC PAYMENT - THANK YOU",
    )
    return out, inn


def look_alike(session: Session, a: dict[str, Account]) -> tuple[Transaction, Transaction]:
    """Same amount out of checking and into savings, no transfer signal."""
    out = f.txn(session, a["chk"], 40_000, "2026-11-05", merchant="Hardware Store")
    inn = f.txn(session, a["sav"], -40_000, "2026-11-06", merchant="Deposit")
    return out, inn


def rerun(session: Session) -> None:
    apply_transfer_rules(session)
    session.flush()
    session.expire_all()


def link_for(session: Session, txn_id: int) -> TransferLink | None:
    return decide._link_with(session, txn_id)


def kind(session: Session, txn: Transaction) -> str | None:
    session.refresh(txn)
    return txn.kind


# --- the decisions survive the matcher ---------------------------------------------


def test_confirm_keeps_the_link_even_when_the_rule_would_drop_it(
    session: Session, accts: dict[str, Account]
) -> None:
    out, inn = card_payment(session, accts)
    rerun(session)
    link = link_for(session, out.id)
    assert link is not None and link.decided_by is None
    decide.confirm(session, link.id, "owner", NOW)
    # The card side no longer reads like a payment: the rule wouldn't match now.
    inn.raw_name = "STORE CREDIT"
    rerun(session)
    kept = link_for(session, out.id)
    assert kept is not None and kept.id == link.id and kept.decided_by == "owner"
    assert kept.confirmed and kind(session, inn) == "transfer"
    assert check_invariants(session) == []


def test_not_transfer_is_never_paired_again(session: Session, accts: dict[str, Account]) -> None:
    out, inn = card_payment(session, accts)
    rerun(session)
    decide.not_transfer(session, [out.id, inn.id], "owner", NOW)
    for _ in range(2):
        rerun(session)
        assert link_for(session, out.id) is None and link_for(session, inn.id) is None
    assert kind(session, out) not in ("transfer", "investment")
    excluded = set(session.scalars(select(TransferExclusion.txn_id)))
    assert excluded == {out.id, inn.id}
    with pytest.raises(decide.DecisionError, match="one transaction"):
        decide.not_transfer(session, [], "owner", NOW)


def test_pair_links_a_look_alike_and_survives(session: Session, accts: dict[str, Account]) -> None:
    out, inn = look_alike(session, accts)
    rerun(session)
    assert link_for(session, out.id) is None
    made = decide.pair(session, out.id, inn.id, "owner", NOW)
    rerun(session)
    link = link_for(session, out.id)
    assert link is not None and link.id == made.link_id and link.rule == "manual"
    assert (kind(session, out), kind(session, inn)) == ("transfer", "transfer")
    assert check_invariants(session) == []


def test_pair_into_brokerage_counts_as_investment(
    session: Session, accts: dict[str, Account]
) -> None:
    out = f.txn(session, accts["chk"], 20_000, "2026-11-02", merchant="Something")
    inn = f.txn(session, accts["brk"], -20_000, "2026-11-03", merchant="Deposit")
    decide.pair(session, out.id, inn.id, "owner", NOW)
    rerun(session)
    assert (kind(session, out), kind(session, inn)) == ("investment", "investment")


def test_pair_replaces_an_automatic_guess_and_clears_exclusions(
    session: Session, accts: dict[str, Account]
) -> None:
    out, inn = card_payment(session, accts)
    rerun(session)
    auto = link_for(session, out.id)
    assert auto is not None
    decide.not_transfer(session, [inn.id], "claude", NOW)
    made = decide.pair(session, out.id, inn.id, "claude", NOW)
    assert made.removed == 1
    assert session.scalar(select(TransferExclusion)) is None
    rerun(session)
    link = link_for(session, out.id)
    assert link is not None and link.decided_by == "claude" and link.rule == "manual"


@pytest.mark.parametrize(
    ("sides", "message"),
    [
        ("same_sign", "money out and the second money in"),
        ("other_amount", "same amount"),
        ("same_account", "different accounts"),
        ("far_apart", "more than 10 days"),
        ("missing", "no transaction"),
    ],
)
def test_pair_rejects_bad_pairs(
    session: Session, accts: dict[str, Account], sides: str, message: str
) -> None:
    chk, sav = accts["chk"], accts["sav"]
    out = f.txn(session, chk, 5_000, "2026-11-01")
    cases = {
        "same_sign": f.txn(session, sav, 5_000, "2026-11-01"),
        "other_amount": f.txn(session, sav, -4_999, "2026-11-01"),
        "same_account": f.txn(session, chk, -5_000, "2026-11-01"),
        "far_apart": f.txn(session, sav, -5_000, "2026-11-20"),
    }
    in_id = cases[sides].id if sides in cases else 99_999
    with pytest.raises(decide.DecisionError, match=message):
        decide.pair(session, out.id, in_id, "owner", NOW)


def test_pair_refuses_a_decided_side_until_undone(
    session: Session, accts: dict[str, Account]
) -> None:
    out, inn = look_alike(session, accts)
    decide.pair(session, out.id, inn.id, "owner", NOW)
    with pytest.raises(decide.DecisionError, match="undo it first"):
        decide.pair(session, out.id, inn.id, "owner", NOW)
    decide.undo(session, out.id)
    rerun(session)
    assert link_for(session, out.id) is None
    assert kind(session, out) not in ("transfer", "investment")


def test_undo_a_confirm_hands_the_link_back_to_the_rules(
    session: Session, accts: dict[str, Account]
) -> None:
    out, _ = card_payment(session, accts)
    rerun(session)
    link = link_for(session, out.id)
    assert link is not None
    decide.confirm(session, link.id, "owner", NOW)
    decide.undo(session, out.id)
    rerun(session)
    again = link_for(session, out.id)
    assert again is not None and again.decided_by is None
    with pytest.raises(decide.DecisionError, match="no transfer decision"):
        decide.undo(session, out.id)


def test_claude_never_changes_the_owners_decisions(
    session: Session, accts: dict[str, Account]
) -> None:
    out, inn = look_alike(session, accts)
    decide.pair(session, out.id, inn.id, "owner", NOW)
    other = f.txn(session, accts["chk"], 7_000, "2026-11-07", merchant="Shop")
    decide.not_transfer(session, [other.id], "owner", NOW)
    for attempt in (
        lambda: decide.undo(session, out.id, "claude"),
        lambda: decide.not_transfer(session, [inn.id], "claude", NOW),
        lambda: decide.undo(session, other.id, "claude"),
    ):
        with pytest.raises(decide.DecisionError, match="owner decided"):
            attempt()
    decide.undo(session, out.id, "owner")  # the owner still can


def test_unknown_decider_is_refused(session: Session, accts: dict[str, Account]) -> None:
    out, _ = look_alike(session, accts)
    with pytest.raises(decide.DecisionError, match="unknown decider"):
        decide.not_transfer(session, [out.id], "someone", NOW)


# --- the review queue ---------------------------------------------------------------


def test_queue_lists_one_sided_and_possible_pairs_but_not_decided(
    session: Session, accts: dict[str, Account]
) -> None:
    one_sided = f.txn(
        session,
        accts["card"],
        -30_000,
        "2026-11-04",
        merchant=None,
        raw_name="PAYMENT - THANK YOU",
        plaid_pfc_primary="LOAN_PAYMENTS",
    )
    out, inn = look_alike(session, accts)
    small_out = f.txn(session, accts["chk"], 1_000, "2026-11-05", merchant="Cafe")
    f.txn(session, accts["sav"], -1_000, "2026-11-05", merchant="Deposit")
    rerun(session)

    queue = review_queue(session, TODAY)
    kinds = {i.kind: i for i in queue.items}
    assert kinds["one_sided"].out.txn_id == one_sided.id
    assert kinds["one_sided"].link_id is not None
    pair = kinds["possible_pair"]
    assert pair.in_ is not None and (pair.out.txn_id, pair.in_.txn_id) == (out.id, inn.id)
    assert small_out.id not in {i.out.txn_id for i in queue.items}  # under $25
    assert queue.total == len(queue.items) == sum(queue.counts.values())

    link_id = kinds["one_sided"].link_id
    assert link_id is not None
    decide.confirm(session, link_id, "owner", NOW)
    decide.not_transfer(session, [out.id, inn.id], "owner", NOW)
    assert review_queue(session, TODAY).items == []


def test_not_transfer_leaves_the_queue_before_the_rules_run(
    session: Session, accts: dict[str, Account]
) -> None:
    one = f.txn(
        session,
        accts["card"],
        -30_000,
        "2026-11-04",
        merchant=None,
        raw_name="PAYMENT - THANK YOU",
        plaid_pfc_primary="LOAN_PAYMENTS",
    )
    rerun(session)
    assert review_queue(session, TODAY).total == 1
    decide.not_transfer(session, [one.id], "owner", NOW)
    assert link_for(session, one.id) is not None  # still there until the rules re-run
    assert review_queue(session, TODAY).total == 0


def test_p2p_funding_is_not_listed(session: Session, accts: dict[str, Account]) -> None:
    from db.models import TransferLink as Link

    out = f.txn(session, accts["chk"], 4_200, "2026-11-04", merchant=None, raw_name="VENMO")
    session.add(
        Link(
            out_txn_id=out.id, in_txn_id=None, rule="p2p_funding", confidence="high", confirmed=True
        )
    )
    session.flush()
    assert review_queue(session, TODAY).total == 0


def test_queue_limit_still_counts_everything(session: Session, accts: dict[str, Account]) -> None:
    for day in (1, 3, 5):
        f.txn(session, accts["chk"], 9_000 + day, f"2026-10-0{day}", merchant="Shop")
        f.txn(session, accts["sav"], -(9_000 + day), f"2026-10-0{day}", merchant="Deposit")
    queue = review_queue(session, TODAY, limit=2)
    assert len(queue.items) == 2 and queue.total == 3
    assert queue.items[0].date > queue.items[1].date  # newest first


# --- the daemon's rules job ---------------------------------------------------------


def test_run_requested_applies_rules_once(session: Session, accts: dict[str, Account]) -> None:
    out, inn = look_alike(session, accts)
    assert run_requested(session, NOW) == 0
    decide.pair(session, out.id, inn.id, "claude", NOW)
    decide.request_rules(session, "claude", NOW)
    session.flush()
    assert run_requested(session, NOW) == 1
    session.flush()
    assert kind(session, out) == "transfer"
    done = session.scalars(select(RulesRequest.done_at)).all()
    assert done and all(d is not None for d in done)
    assert run_requested(session, NOW) == 0


# --- the CLI ------------------------------------------------------------------------


@pytest.fixture
def cli_db(migrated_url: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    ensure_views(migrated_url)
    monkeypatch.setenv("DATABASE_URL", migrated_url)
    db_session.get_engine.cache_clear()
    yield
    db_session.get_engine.cache_clear()


def test_cli_review_pair_undo(
    session: Session, accts: dict[str, Account], cli_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    out, inn = look_alike(session, accts)
    session.commit()
    monkeypatch.setattr(cli, "now_local", lambda: NOW)
    runner = CliRunner()

    shown = runner.invoke(cli.app, ["transfers", "review"])
    assert shown.exit_code == 0, shown.output
    assert "possible_pair" in shown.output and f"#{out.id}" in shown.output

    paired = runner.invoke(cli.app, ["transfers", "pair", str(out.id), str(inn.id)])
    assert paired.exit_code == 0, paired.output
    session.expire_all()
    assert kind(session, out) == "transfer"
    assert "Nothing to review." in runner.invoke(cli.app, ["transfers", "review"]).output

    bad = runner.invoke(cli.app, ["transfers", "pair", str(out.id), str(inn.id)])
    assert bad.exit_code == 1 and "undo it first" in bad.output

    undone = runner.invoke(cli.app, ["transfers", "undo", str(out.id)])
    assert undone.exit_code == 0, undone.output
    session.expire_all()
    assert kind(session, out) not in ("transfer", "investment")

    rejected = runner.invoke(cli.app, ["transfers", "not-transfer", str(out.id), str(inn.id)])
    assert rejected.exit_code == 0, rejected.output
    plain = runner.invoke(cli.app, ["transfers"])  # the old re-run still works
    assert plain.exit_code == 0, plain.output
