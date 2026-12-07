import datetime as dt
from decimal import Decimal

import pytest

from sync.mapping import (
    account_fields,
    account_type,
    balance_fields,
    clean_mask,
    to_cents,
    to_date,
    transaction_fields,
)
from tests.fakes import ptxn


@pytest.mark.parametrize(
    ("amount", "cents"),
    [
        (12.34, 1234),
        (-12.34, -1234),
        (0.1 + 0.2, 30),  # 0.30000000000000004 must not become 30.000000000000004 cents
        (1e-2, 1),
        (19.99, 1999),
        (1234567.89, 123456789),
        (0, 0),
        (5, 500),
        ("7.10", 710),
        (Decimal("3.005"), 300),  # banker's rounding at half-cent
        (Decimal("3.015"), 302),
        (89.4, 8940),
    ],
)
def test_to_cents(amount: object, cents: int) -> None:
    assert to_cents(amount) == cents  # type: ignore[arg-type]


def test_to_cents_none_and_bad_input() -> None:
    assert to_cents(None) is None
    for bad in ("abc", float("nan"), float("inf")):
        with pytest.raises(ValueError):
            to_cents(bad)
    with pytest.raises(TypeError):
        to_cents(True)


def test_every_float_with_two_decimals_round_trips() -> None:
    for cents in range(-100_000, 100_000, 7):
        assert to_cents(cents / 100) == cents


def test_to_date() -> None:
    assert to_date("2026-11-10") == dt.date(2026, 11, 10)
    assert to_date(dt.date(2026, 1, 2)) == dt.date(2026, 1, 2)
    assert to_date(dt.datetime(2026, 1, 2, 23, 0, tzinfo=dt.UTC)) == dt.date(2026, 1, 2)
    assert to_date(None) is None


def test_transaction_fields_keep_plaid_sign_and_fields() -> None:
    f = transaction_fields(
        ptxn("t1", -2500.00, merchant="ACME PAYROLL", pfc=("INCOME", "INCOME_WAGES"))
    )
    assert f["amount_cents"] == -250_000  # money in stays negative
    assert f["plaid_pfc_primary"] == "INCOME"
    assert f["raw_name"] == "POS ACME PAYROLL #123"  # original_description preferred
    assert f["date"] == dt.date(2026, 11, 10)


def test_transaction_fields_truncate_and_default_currency() -> None:
    t = ptxn("t2", 1.0, merchant="X" * 999)
    t["iso_currency_code"] = None
    t["original_description"] = "Y" * 2000
    f = transaction_fields(t)
    assert len(f["merchant_name"]) == 200 and len(f["raw_name"]) == 500
    assert f["iso_currency"] == "USD"


def test_transaction_missing_amount_rejected() -> None:
    t = ptxn("t3", 1.0)
    t["amount"] = None
    with pytest.raises(ValueError):
        transaction_fields(t)


def test_account_helpers() -> None:
    assert clean_mask("001234") == "1234" and clean_mask(None) is None
    assert account_type("payroll") == "other" and account_type("credit") == "credit"
    f = account_fields(
        {"account_id": "a", "name": "", "mask": "9", "type": "loan", "subtype": None}
    )
    assert (f["name"], f["mask"], f["type"]) == ("Account", "9", "loan")


def test_balance_fields() -> None:
    assert balance_fields({"balances": {"current": 110.5, "available": None, "limit": 5000}}) == {
        "current_cents": 11050,
        "available_cents": None,
        "limit_cents": 500000,
    }
