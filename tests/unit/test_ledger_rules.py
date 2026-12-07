"""Bank-specific patterns as a config (CLAUDE.md §2 Phase 6a, §14): defaults and overrides."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from common.ledger_rules import (
    LedgerRules,
    current_rules,
    load_rules,
    rules_from_mapping,
    use_rules,
)
from db.views import view_statements
from sync.rules.transfers import Candidate, is_issuer_payment, match_transfers

REPO = Path(__file__).resolve().parents[2]

# account -> (id, type, institution name)
ACCOUNTS = {
    "CHK": (1, "depository", "First Community Bank"),
    "CASHAPP": (2, "depository", "Cash App"),
    "VENMO": (3, "depository", "Venmo"),
    "VANGUARD": (4, "investment", "Vanguard"),
    "CARD": (5, "credit", "Regional Credit Union"),
}


def c(acct: str, cents: int, day: int, text: str, pfc: str | None = None, *, id: int) -> Candidate:
    aid, typ, name = ACCOUNTS[acct]
    primary = pfc.split("_")[0] + "_" + pfc.split("_")[1] if pfc else None
    return Candidate(
        id=id,
        account_id=aid,
        account_type=typ,
        institution_key=name.lower(),
        institution_name=name,
        date=dt.date(2026, 11, 1) + dt.timedelta(days=day),
        amount_cents=cents,
        text=text,
        pfc_primary=primary,
        pfc_detailed=pfc,
    )


CASH_APP_RULES = LedgerRules(
    p2p_wallets=("CASH APP",),
    p2p_bank_transfers=(r"\bCASH\s+APP\b",),
)


# --- defaults ---------------------------------------------------------------------


def test_example_file_is_the_defaults() -> None:
    assert load_rules(REPO / "ledger_rules.example.toml") == LedgerRules()


def test_no_file_means_defaults() -> None:
    assert load_rules("") == LedgerRules() == load_rules(None)


def test_default_wallet_sql_is_unchanged() -> None:
    assert LedgerRules().wallet_sql("inst.name") == (
        "(UPPER(inst.name) LIKE '%VENMO%' OR UPPER(inst.name) LIKE '%PAYPAL%')"
    )


def test_defaults_pair_venmo_but_not_another_wallet() -> None:
    venmo = [c("CHK", 5_000, 0, "VENMO CASHOUT", id=1), c("VENMO", -5_000, 0, "TRANSFER", id=2)]
    assert [m.rule for m in match_transfers(venmo)] == ["p2p"]
    cash_app = [
        c("CHK", 5_000, 0, "CASH APP*TRANSFER", id=3),
        c("CASHAPP", -5_000, 0, "TRANSFER", id=4),
    ]
    assert match_transfers(cash_app) == []


# --- overrides --------------------------------------------------------------------


def test_another_wallet_from_config() -> None:
    rows = [
        c("CHK", 5_000, 0, "CASH APP*TRANSFER", id=1),
        c("CASHAPP", -5_000, 0, "TRANSFER", id=2),
    ]
    with use_rules(CASH_APP_RULES):
        assert [m.rule for m in match_transfers(rows)] == ["p2p"]
        # Venmo is no longer a wallet once the list is replaced.
        venmo = [c("CHK", 5_000, 0, "VENMO", id=3), c("VENMO", -5_000, 0, "TRANSFER", id=4)]
        assert match_transfers(venmo) == []
    assert current_rules() == LedgerRules()  # the override ends with the block


def test_another_brokerage_from_config() -> None:
    out = c("CHK", 25_000, 0, "VANGUARD BUY", "TRANSFER_OUT_INVESTMENT_AND_RETIREMENT_FUNDS", id=1)
    assert match_transfers([out]) == []  # not a known brokerage by default
    with use_rules(LedgerRules(brokerages=(r"\bVANGUARD\b",))):
        (m,) = match_transfers([out])
    assert (m.rule, m.kind) == ("brokerage", "investment")


def test_another_card_issuer_from_config() -> None:
    text = "REGIONAL CU CARD PAYMENT"
    assert not is_issuer_payment(text)
    with use_rules(LedgerRules(card_issuers=(r"REGIONAL\s+CU",))):
        assert is_issuer_payment(text)
        assert not is_issuer_payment("CHASE CARD PAYMENT")  # the issuer list was replaced
        assert is_issuer_payment("PAYMENT - THANK YOU")  # phrases keep their defaults


def test_empty_lists_never_match() -> None:
    rules = LedgerRules(
        card_issuers=(),
        card_payment_phrases=(),
        p2p_wallets=(),
        p2p_bank_transfers=(),
        p2p_cashouts=(),
        brokerages=(),
    )
    assert rules.wallet_sql("inst.name") == "FALSE"
    for pattern in (rules.issuer_payment, rules.p2p_wallet, rules.brokerage, rules.p2p_bank):
        assert pattern.search("VENMO FIDELITY PAYMENT - THANK YOU") is None


def test_views_follow_the_wallet_list() -> None:
    def reimbursement_sql() -> str:
        (stmt,) = [s for s in view_statements() if "CREATE VIEW v_ledger_all" in s]
        return stmt

    assert "LIKE '%VENMO%'" in reimbursement_sql()
    with use_rules(CASH_APP_RULES):
        sql = reimbursement_sql()
    assert "LIKE '%CASH APP%'" in sql and "VENMO" not in sql
    assert "__P2P_WALLET_MATCH__" not in sql


# --- the file ---------------------------------------------------------------------


def test_file_overrides_only_the_keys_it_has(tmp_path: Path) -> None:
    file = tmp_path / "rules.toml"
    file.write_text("[brokerage]\nnames = ['\\bVANGUARD\\b']\n")
    rules = load_rules(file)
    assert rules.brokerages == (r"\bVANGUARD\b",)
    assert rules.p2p_wallets == LedgerRules().p2p_wallets


def test_setting_points_at_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from common import ledger_rules
    from common.config import get_settings

    file = tmp_path / "rules.toml"
    file.write_text("[p2p]\nwallets = ['CASH APP']\n")
    monkeypatch.setenv("LEDGER_RULES_FILE", str(file))
    get_settings.cache_clear()
    assert current_rules().p2p_wallets == ("CASH APP",)
    monkeypatch.delenv("LEDGER_RULES_FILE")
    ledger_rules._configured.cache_clear()
    assert current_rules() == LedgerRules()


def test_reading_rules_never_caches_the_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Building views reads the rules; that must not freeze DATABASE_URL early."""
    from common.config import get_settings

    view_statements()
    monkeypatch.setenv("DATABASE_URL", "sqlite:///elsewhere.db")
    assert get_settings().database_url == "sqlite:///elsewhere.db"


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"wallets": {"names": ["X"]}}, "unknown section"),
        ({"p2p": {"wallet": ["X"]}}, "unknown key"),
        ({"p2p": {"wallets": "VENMO"}}, "must be a list"),
        ({"p2p": {"wallets": ["venmo"]}}, "upper-case"),
        ({"p2p": {"wallets": ["O'BRIEN PAY"]}}, "upper-case"),  # would break the SQL
        ({"brokerage": {"names": ["(unclosed"]}}, "bad pattern"),
        ({"brokerage": {"names": [3]}}, "list of strings"),
    ],
)
def test_bad_config_is_refused(data: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        rules_from_mapping(data)  # type: ignore[arg-type]


def test_missing_or_broken_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="not found"):
        load_rules(tmp_path / "nope.toml")
    bad = tmp_path / "bad.toml"
    bad.write_text("[p2p\n")
    with pytest.raises(ValueError, match="not valid TOML"):
        load_rules(bad)
