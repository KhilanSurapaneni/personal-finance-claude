"""Map Plaid API payloads onto ledger columns.

All money becomes integer cents here, and nowhere else. Plaid sends amounts as
JSON numbers (floats in Python); they are converted via their shortest decimal
string (``str(12.34) == "12.34"``) so no binary floating-point error leaks in.
Sign is kept exactly as Plaid sends it: positive = money out of the account.
"""

from __future__ import annotations

import datetime as dt
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from typing import Any

from db.models import ACCOUNT_TYPES

_CENT = Decimal("0.01")

# Column limits (SQLite doesn't enforce VARCHAR lengths; Postgres would).
_MAX = {"merchant_name": 200, "raw_name": 500, "pfc_primary": 64, "pfc_detailed": 128}


def to_cents(amount: float | int | str | Decimal | None) -> int | None:
    """Convert a Plaid money amount to integer cents (``None`` stays ``None``)."""
    if amount is None:
        return None
    if isinstance(amount, bool):
        raise TypeError("boolean is not a money amount")
    try:
        value = Decimal(str(amount))
    except InvalidOperation as exc:
        raise ValueError(f"not a money amount: {amount!r}") from exc
    if not value.is_finite():
        raise ValueError(f"not a finite money amount: {amount!r}")
    return int(value.quantize(_CENT, rounding=ROUND_HALF_EVEN) * 100)


def to_date(value: Any) -> dt.date | None:
    """Accept a ``date``, ``datetime`` or ISO string; return a ``date``."""
    if value is None or value == "":
        return None
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    return dt.date.fromisoformat(str(value)[:10])


def _text(value: Any, limit: int) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text[:limit] if text else None


def _enum(value: Any) -> str | None:
    """Plaid enum models stringify to their value; plain strings pass through."""
    return None if value is None else str(value)


def transaction_fields(txn: dict[str, Any]) -> dict[str, Any]:
    """Ledger column values for one Plaid transaction (excluding ``account_id``)."""
    pfc = txn.get("personal_finance_category") or {}
    amount = to_cents(txn.get("amount"))
    date = to_date(txn.get("date"))
    if amount is None or date is None:
        raise ValueError("transaction is missing amount or date")
    return {
        "plaid_transaction_id": str(txn["transaction_id"]),
        "date": date,
        "authorized_date": to_date(txn.get("authorized_date")),
        "amount_cents": amount,
        "iso_currency": (
            txn.get("iso_currency_code") or txn.get("unofficial_currency_code") or "USD"
        )[:3],
        "merchant_name": _text(txn.get("merchant_name"), _MAX["merchant_name"]),
        "raw_name": _text(txn.get("original_description") or txn.get("name"), _MAX["raw_name"]),
        "plaid_pfc_primary": _text(pfc.get("primary"), _MAX["pfc_primary"]),
        "plaid_pfc_detailed": _text(pfc.get("detailed"), _MAX["pfc_detailed"]),
        "payment_channel": _text(_enum(txn.get("payment_channel")), 20),
        "pending": bool(txn.get("pending")),
        "pending_transaction_id": _text(txn.get("pending_transaction_id"), 64),
    }


def clean_mask(mask: Any) -> str | None:
    """Keep at most the last four characters of an account mask."""
    if mask is None:
        return None
    text = str(mask).strip()
    return text[-4:] if text else None


def account_type(value: Any) -> str:
    """Plaid account type, or ``other`` for types the ledger doesn't model."""
    text = str(value).lower() if value is not None else "other"
    return text if text in ACCOUNT_TYPES else "other"


def account_fields(acct: dict[str, Any]) -> dict[str, Any]:
    """Ledger column values for one Plaid account (excluding ``item_id``)."""
    balances = acct.get("balances") or {}
    return {
        "plaid_account_id": str(acct["account_id"]),
        "name": _text(acct.get("name"), 200) or "Account",
        "official_name": _text(acct.get("official_name"), 200),
        "mask": clean_mask(acct.get("mask")),
        "type": account_type(acct.get("type")),
        "subtype": _text(_enum(acct.get("subtype")), 40),
        "iso_currency": (balances.get("iso_currency_code") or "USD")[:3],
    }


def balance_fields(acct: dict[str, Any]) -> dict[str, int | None]:
    """Balance snapshot values (cents) for one Plaid account."""
    balances = acct.get("balances") or {}
    return {
        "current_cents": to_cents(balances.get("current")),
        "available_cents": to_cents(balances.get("available")),
        "limit_cents": to_cents(balances.get("limit")),
    }


def _quantity(value: Any) -> float | None:
    """A share count (not money): kept as a float, rejected if not finite."""
    if value is None or isinstance(value, bool):
        return None
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):
        raise ValueError(f"not a finite quantity: {value!r}")
    return number


def _currency(row: dict[str, Any]) -> str:
    return str(row.get("iso_currency_code") or row.get("unofficial_currency_code") or "USD")[:3]


def security_fields(sec: dict[str, Any]) -> dict[str, Any]:
    """Column values for one Plaid security."""
    return {
        "plaid_security_id": str(sec["security_id"]),
        "ticker": _text(sec.get("ticker_symbol"), 16),
        "name": _text(sec.get("name"), 200),
        "type": _text(_enum(sec.get("type")), 32),
        "is_cash_equivalent": bool(sec.get("is_cash_equivalent")),
    }


def holding_fields(h: dict[str, Any]) -> dict[str, Any]:
    """Column values for one Plaid holding (without account, security and date)."""
    value = to_cents(h.get("institution_value"))
    if value is None:
        raise ValueError("holding is missing its value")
    return {
        "quantity": _quantity(h.get("quantity")) or 0.0,
        "value_cents": value,
        "cost_basis_cents": to_cents(h.get("cost_basis")),
        "iso_currency": _currency(h),
    }


def investment_txn_fields(t: dict[str, Any]) -> dict[str, Any]:
    """Column values for one Plaid investment transaction (without account/security)."""
    amount = to_cents(t.get("amount"))
    date = to_date(t.get("date"))
    if amount is None or date is None:
        raise ValueError("investment transaction is missing amount or date")
    return {
        "plaid_investment_transaction_id": str(t["investment_transaction_id"]),
        "date": date,
        "name": _text(t.get("name"), 300),
        "type": _text(_enum(t.get("type")), 16) or "other",
        "subtype": _text(_enum(t.get("subtype")), 40),
        "quantity": _quantity(t.get("quantity")),
        "amount_cents": amount,
        "fees_cents": to_cents(t.get("fees")),
        "iso_currency": _currency(t),
    }
