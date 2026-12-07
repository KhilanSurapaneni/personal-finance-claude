"""Big-bucket categorization: rule matching, defaults, precedence, DB application, CLI."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import Engine, func, select, text
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from db.models import Account, CategoryRule, Transaction, TransferLink
from sync import cli
from sync.rules.categories import (
    DEFAULT_RULES,
    InvalidRuleError,
    Rule,
    apply_categories,
    classify,
    default_bucket,
    kind_for,
    load_rules,
    seed_default_rules,
)
from sync.rules.ledger import apply_ledger_rules
from tests import factories as f


def t(
    cents: int,
    merchant: str | None = None,
    raw: str | None = None,
    pfc: str | None = None,
    detailed: str | None = None,
    account_id: int = 1,
) -> SimpleNamespace:
    return SimpleNamespace(
        account_id=account_id,
        amount_cents=cents,
        merchant_name=merchant,
        raw_name=raw,
        plaid_pfc_primary=pfc,
        plaid_pfc_detailed=detailed,
    )


def rule(bucket: str, rid: int = 1, priority: int = 10, **kw: object) -> Rule:
    return Rule(id=rid, priority=priority, bucket=bucket, **kw)  # type: ignore[arg-type]


# --- kind and default buckets ----------------------------------------------------


@pytest.mark.parametrize(
    ("bucket", "cents", "kind"),
    [
        ("Income", -500_000, "income"),
        ("Travel", 42_000, "spend"),
        ("Travel", -42_000, "refund"),
        ("Everything else", 0, "spend"),
    ],
)
def test_kind_for(bucket: str, cents: int, kind: str) -> None:
    assert kind_for(bucket, cents) == kind


@pytest.mark.parametrize(
    ("txn", "bucket"),
    [
        (t(-300_000, pfc="INCOME", detailed="INCOME_WAGES"), "Income"),
        (t(30_000, pfc="INCOME"), "Everything else"),  # money out can't be income
        (t(45_000, pfc="TRAVEL", detailed="TRAVEL_FLIGHTS"), "Travel"),
        (
            t(2_100, pfc="TRANSPORTATION", detailed="TRANSPORTATION_TAXIS_AND_RIDE_SHARES"),
            "Everything else",
        ),  # rideshares aren't trips
        (t(180_000, pfc="RENT_AND_UTILITIES", detailed="RENT_AND_UTILITIES_RENT"), "Rent"),
        (
            t(8_000, pfc="RENT_AND_UTILITIES", detailed="RENT_AND_UTILITIES_INTERNET_AND_CABLE"),
            "Everything else",
        ),
        (t(500), "Everything else"),
    ],
)
def test_default_bucket(txn: SimpleNamespace, bucket: str) -> None:
    assert default_bucket(txn) == bucket


# --- rule matching ---------------------------------------------------------------


def test_merchant_match_is_case_insensitive_on_either_field() -> None:
    r = rule("Rent", match_merchant="acme property")
    assert r.matches(t(180_000, raw="ACME PROPERTY MGMT WEB PMT"))
    assert r.matches(t(180_000, merchant="Acme Property"))
    assert not r.matches(t(180_000, raw="ACME HARDWARE"))


def test_all_conditions_must_hold() -> None:
    r = rule("Tuition", match_merchant="BURSAR", match_account_id=7, min_cents=100_000)
    assert r.matches(t(450_000, raw="UNIV BURSAR", account_id=7))
    assert not r.matches(t(450_000, raw="UNIV BURSAR", account_id=8))
    assert not r.matches(t(5_000, raw="UNIV BURSAR", account_id=7))  # parking fee


def test_amount_bounds_use_magnitude() -> None:
    r = rule("Rent", match_merchant="ACME", min_cents=100_000, max_cents=250_000)
    assert r.matches(t(180_000, raw="ACME"))
    assert r.matches(t(-180_000, raw="ACME"))  # deposit returned → refund in Rent
    assert not r.matches(t(300_000, raw="ACME"))


def test_pfc_matches_primary_or_detailed() -> None:
    assert rule("Travel", match_pfc="TRAVEL").matches(t(1, pfc="TRAVEL"))
    assert rule("Travel", match_pfc="TRAVEL_LODGING").matches(t(1, detailed="TRAVEL_LODGING"))
    assert not rule("Travel", match_pfc="TRAVEL").matches(t(1, pfc="TRANSPORTATION"))


def test_income_rules_only_match_money_in() -> None:
    r = rule("Income", match_merchant="INTEREST")
    assert r.matches(t(-422, raw="INTEREST PAID"))
    assert not r.matches(t(3_100, raw="INTEREST CHARGE ON PURCHASES"))


@pytest.mark.parametrize(
    "kw",
    [
        {"bucket": "Transfers", "match_merchant": "X"},
        {"bucket": "Investments", "match_merchant": "X"},
        {"bucket": "Groceries", "match_merchant": "X"},
        {"bucket": "Rent"},  # no condition → would match everything
        {"bucket": "Rent", "match_merchant": "   "},
        {"bucket": "Rent", "match_merchant": "X", "min_cents": -1},
        {"bucket": "Rent", "match_merchant": "X", "min_cents": 10, "max_cents": 5},
    ],
)
def test_invalid_rules_rejected(kw: dict[str, object]) -> None:
    with pytest.raises(InvalidRuleError):
        Rule(id=1, priority=1, **kw)  # type: ignore[arg-type]


def test_lowest_priority_wins_then_defaults() -> None:
    rules = [
        rule("Rent", rid=1, priority=5, match_merchant="ACME"),
        rule("Travel", rid=2, priority=50, match_merchant="ACME"),
    ]
    assert classify(t(1_000, raw="ACME"), rules) == ("spend", "Rent", 1)
    assert classify(t(-9_000, pfc="TRAVEL"), rules) == ("refund", "Travel", None)


def test_default_rules_are_valid_and_cover_sandbox_interest() -> None:
    rules = [
        Rule(id=i, **{k: v for k, v in spec.items() if k != "note"})  # type: ignore[arg-type]
        for i, spec in enumerate(DEFAULT_RULES)
    ]
    assert classify(t(-422, raw="INTRST PYMNT", pfc="TRANSFER_IN"), rules)[:2] == (
        "income",
        "Income",
    )
    assert classify(t(-585_000, raw="ACME CORP PAYROLL PPD"), rules)[:2] == ("income", "Income")


# --- database --------------------------------------------------------------------


@pytest.fixture
def chk(session: Session) -> Account:
    return f.account(session, type="depository", name="Checking")


def add_rule(session: Session, bucket: str, priority: int = 10, **kw: object) -> CategoryRule:
    r = CategoryRule(bucket=bucket, priority=priority, **kw)
    session.add(r)
    session.flush()
    return r


def test_apply_classifies_and_is_idempotent(session: Session, chk: Account) -> None:
    rent = f.txn(session, chk, 180_000, "2026-11-01", merchant=None, raw_name="ACME PROPERTY")
    coffee = f.txn(session, chk, 450, "2026-11-02")
    add_rule(session, "Rent", match_merchant="ACME PROPERTY")
    first = apply_categories(session)
    assert (rent.kind, rent.bucket) == ("spend", "Rent")
    assert (coffee.kind, coffee.bucket) == ("spend", "Everything else")
    assert first.changed == 2 and first.by_bucket == {"Rent": 1, "Everything else": 1}
    assert apply_categories(session).changed == 0


def test_disabling_a_rule_reclassifies(session: Session, chk: Account) -> None:
    rent = f.txn(session, chk, 180_000, "2026-11-01", merchant=None, raw_name="ACME PROPERTY")
    r = add_rule(session, "Rent", match_merchant="ACME PROPERTY")
    apply_categories(session)
    r.enabled = False
    session.flush()
    apply_categories(session)
    assert rent.bucket == "Everything else"


def test_transfer_owned_rows_are_untouched(session: Session, chk: Account) -> None:
    moved = f.txn(session, chk, 5_000, "2026-11-01", kind="transfer", bucket="Transfers")
    removed = f.txn(session, chk, 700, "2026-11-01")
    removed.removed_at = removed.created_at
    apply_categories(session)
    assert (moved.kind, moved.bucket) == ("transfer", "Transfers")
    assert removed.kind is None


def test_invalid_db_rule_is_skipped(session: Session, chk: Account) -> None:
    add_rule(session, "Transfers", match_merchant="VENMO")  # allowed by the DB, not by us
    add_rule(session, "Rent", match_merchant="ACME")
    assert [r.bucket for r in load_rules(session)] == ["Rent"]


def test_seed_only_into_empty_table(session: Session) -> None:
    assert seed_default_rules(session) == len(DEFAULT_RULES)
    assert seed_default_rules(session) == 0


def test_unpaired_paycheck_labeled_transfer_is_income(session: Session, chk: Account) -> None:
    pay = f.txn(
        session,
        chk,
        -585_000,
        "2026-11-15",
        merchant=None,
        raw_name="ACH CREDIT GUSTO PAY 123456",
        plaid_pfc_primary="TRANSFER_IN",
        plaid_pfc_detailed="TRANSFER_IN_DEPOSIT",
    )
    apply_ledger_rules(session, categories=True)
    assert (pay.kind, pay.bucket) == ("income", "Income")
    assert session.scalar(select(func.count(TransferLink.id))) == 0


def test_naming_rule_never_breaks_a_real_card_payment(session: Session, chk: Account) -> None:
    card = f.account(session, type="credit", name="Card")
    out = f.txn(
        session, chk, 90_000, "2026-11-01", merchant=None, raw_name="CHASE CREDIT CRD AUTOPAY"
    )
    f.txn(
        session,
        card,
        -90_000,
        "2026-11-02",
        merchant=None,
        raw_name="AUTOMATIC PAYMENT - THANK YOU",
    )
    add_rule(session, "Rent", match_merchant="CHASE")  # an over-broad owner rule
    apply_ledger_rules(session, categories=True)
    assert out.kind == "transfer"


def test_refund_nets_against_bucket_spend(session: Session, chk: Account) -> None:
    f.txn(session, chk, 42_000, "2026-11-03", merchant="Delta", plaid_pfc_primary="TRAVEL")
    f.txn(session, chk, -12_000, "2026-11-20", merchant="Delta", plaid_pfc_primary="TRAVEL")
    apply_ledger_rules(session, categories=True)
    session.commit()
    (spend,) = session.execute(
        text("SELECT spend_cents FROM v_monthly_cash_flow WHERE bucket = 'Travel'")
    ).one()
    assert spend == 30_000


def test_whole_ledger_rerun_is_noop(session: Session, chk: Account) -> None:
    f.txn(session, chk, 180_000, "2026-11-01", merchant=None, raw_name="ACME PROPERTY")
    f.txn(
        session,
        chk,
        -6_000,
        "2026-11-16",
        merchant=None,
        raw_name="ZELLE FROM SAM",
        plaid_pfc_primary="TRANSFER_IN",
    )
    seed_default_rules(session)
    apply_ledger_rules(session, categories=True)
    again = apply_ledger_rules(session, categories=True)
    assert again.categories.changed == 0
    assert (again.transfers.created, again.transfers.deleted) == (0, 0)
    assert session.scalar(select(Transaction.id).where(Transaction.kind.is_(None))) is None


# --- CLI -------------------------------------------------------------------------


@pytest.fixture
def cli_db(engine: Engine, migrated_url: str, monkeypatch: pytest.MonkeyPatch) -> Engine:
    from common import config

    monkeypatch.setenv("DATABASE_URL", migrated_url)
    monkeypatch.setenv("ENABLE_CATEGORIES", "1")
    config.get_settings.cache_clear()
    monkeypatch.setattr(cli, "get_engine", lambda: engine)
    return engine


def test_cli_add_list_disable(cli_db: Engine, session: Session, chk: Account) -> None:
    f.txn(session, chk, 180_000, "2026-11-01", merchant=None, raw_name="ACME PROPERTY MGMT")
    session.commit()
    runner = CliRunner()
    added = runner.invoke(
        cli.app,
        ["rules", "add", "--bucket", "Rent", "--merchant", "ACME PROPERTY", "--min", "1000"],
    )
    assert added.exit_code == 0, added.output
    assert "default category rules" in added.output and "matches 1 transactions" in added.output
    listed = runner.invoke(cli.app, ["rules", "list"])
    assert "merchant~'ACME PROPERTY' >=$1000.00" in listed.output
    rule_id = session.scalar(
        select(CategoryRule.id).where(CategoryRule.bucket == "Rent", CategoryRule.priority == 10)
    )
    assert runner.invoke(cli.app, ["rules", "disable", str(rule_id)]).exit_code == 0
    applied = runner.invoke(cli.app, ["rules", "apply"])
    assert applied.exit_code == 0 and "Invariants OK." in applied.output


@pytest.mark.parametrize(
    "args",
    [
        ["--bucket", "Transfers", "--merchant", "VENMO"],
        ["--bucket", "Rent"],
        ["--bucket", "Rent", "--merchant", "X", "--min", "abc"],
        ["--bucket", "Rent", "--merchant", "X", "--min", "1.005"],
    ],
)
def test_cli_add_rejects_bad_rules(cli_db: Engine, args: list[str]) -> None:
    result = CliRunner().invoke(cli.app, ["rules", "add", *args])
    assert result.exit_code != 0


# --- categories switched off (the default) -----------------------------------------


def test_off_by_default_derives_kind_only(session: Session, chk: Account) -> None:
    rent = f.txn(
        session,
        chk,
        180_000,
        "2026-11-01",
        merchant=None,
        raw_name="ACME PROPERTY",
        plaid_pfc_primary="RENT_AND_UTILITIES",
        plaid_pfc_detailed="RENT_AND_UTILITIES_RENT",
    )
    pay = f.txn(
        session,
        chk,
        -400_000,
        "2026-11-14",
        merchant=None,
        raw_name="ACME PAYROLL",
        plaid_pfc_primary="INCOME",
        plaid_pfc_detailed="INCOME_WAGES",
    )
    back = f.txn(session, chk, -2_000, "2026-11-15", merchant="Target")
    add_rule(session, "Rent", match_merchant="ACME PROPERTY")  # saved, but ignored while off
    summary = apply_ledger_rules(session)
    assert (rent.kind, rent.bucket) == ("spend", "Everything else")
    assert (pay.kind, pay.bucket) == ("income", "Income")
    assert back.kind == "refund"
    assert summary.categories.by_rule == {}


def test_off_mode_unpaired_transfer_labels(session: Session, chk: Account) -> None:
    zelle_in = f.txn(
        session,
        chk,
        -6_000,
        "2026-11-16",
        merchant=None,
        raw_name="ZELLE FROM SAM",
        plaid_pfc_primary="TRANSFER_IN",
    )
    zelle_out = f.txn(
        session,
        chk,
        70_000,
        "2026-11-17",
        merchant=None,
        raw_name="ZELLE TO MORGAN LEE",
        plaid_pfc_primary="TRANSFER_OUT",
    )
    apply_ledger_rules(session)
    assert (zelle_in.kind, zelle_out.kind) == ("income", "spend")


def test_db_upgrade_does_not_seed_rules_while_off(
    engine: Engine, migrated_url: str, monkeypatch: pytest.MonkeyPatch, session: Session
) -> None:
    from common import config

    monkeypatch.setenv("DATABASE_URL", migrated_url)
    config.get_settings.cache_clear()
    monkeypatch.setattr(cli, "get_engine", lambda: engine)
    result = CliRunner().invoke(cli.app, ["db", "upgrade"])
    assert result.exit_code == 0, result.output
    assert session.scalar(select(func.count(CategoryRule.id))) == 0
