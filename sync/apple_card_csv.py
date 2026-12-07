"""Apple Card CSV import (CLAUDE.md §2 Phase 3, §14: CSV fallback for Apple Card).

Plaid can't reach Apple Card without Apple's FinanceKit, so its history comes
from the CSV export in Wallet (Apple Card → Card Balance → Statements → Export
Transactions; Wallet exports one statement per file, or use a combined export).

Columns: ``Transaction Date, Clearing Date, Description, Merchant, Category,
Type, Amount (USD), Purchased By``. Amounts already use Plaid's sign: purchases
positive (money owed goes up), payments and credits negative. ``Purchased By``
is a person's name and is never stored.

How rows land in the ledger:

- One Item (``source = csv``, no token, never synced from Plaid, no Plaid slot)
  with one credit account, "Apple Card".
- ``date`` = clearing date (Plaid's posted date); ``authorized_date`` = the
  transaction date.
- Apple's ``Type``/``Category`` become Plaid-style categories so every rule and
  tool works unchanged: a ``Payment`` is a card payment (pairs with the
  "APPLECARD GSBANK" debit in checking, or stands alone as a one-sided
  transfer); a ``Credit`` is a merchant refund; ``Debit`` (Daily Cash
  adjustment) is a small charge.
- Each row gets a stable id from (transaction date, amount, description) plus a
  counter for identical rows, so re-importing an overlapping file is a no-op.
- Re-importing a file replaces what's known for the dates it covers: earlier
  imported rows in that range that aren't in the new file are soft-deleted.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from common.config import PlaidEnv
from db.models import Account, BalanceSnapshot, Institution, Item, Transaction
from sync.mapping import to_cents

KEY = "csv:apple_card"
INSTITUTION_NAME = "Apple Card"
ACCOUNT_ID = f"{KEY}:card"
AMOUNT_COLUMN = "Amount (USD)"
REQUIRED = (
    "Transaction Date",
    "Clearing Date",
    "Description",
    "Merchant",
    "Category",
    "Type",
    AMOUNT_COLUMN,
)

# Apple's purchase categories -> Plaid personal finance category (primary, detailed).
CATEGORY_PFC: dict[str, tuple[str, str]] = {
    "Restaurants": ("FOOD_AND_DRINK", "FOOD_AND_DRINK_RESTAURANT"),
    "Grocery": ("FOOD_AND_DRINK", "FOOD_AND_DRINK_GROCERIES"),
    "Alcohol": ("FOOD_AND_DRINK", "FOOD_AND_DRINK_BEER_WINE_AND_LIQUOR"),
    "Transportation": ("TRANSPORTATION", "TRANSPORTATION_OTHER_TRANSPORTATION"),
    "Gas": ("TRANSPORTATION", "TRANSPORTATION_GAS"),
    "Airlines": ("TRAVEL", "TRAVEL_FLIGHTS"),
    "Hotels": ("TRAVEL", "TRAVEL_LODGING"),
    "Travel": ("TRAVEL", "TRAVEL_OTHER_TRAVEL"),
    "Entertainment": ("ENTERTAINMENT", "ENTERTAINMENT_OTHER_ENTERTAINMENT"),
    "Shopping": ("GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE"),
    "Medical": ("MEDICAL", "MEDICAL_OTHER_MEDICAL"),
    "Health": ("MEDICAL", "MEDICAL_OTHER_MEDICAL"),
    "Utilities": ("RENT_AND_UTILITIES", "RENT_AND_UTILITIES_OTHER_UTILITIES"),
}
PAYMENT_PFC = ("LOAN_PAYMENTS", "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT")
KNOWN_TYPES = frozenset({"Purchase", "Payment", "Credit", "Debit", "Installment", "Interest"})


class CsvFormatError(ValueError):
    """The file isn't an Apple Card export we understand (message names the row)."""


@dataclass(frozen=True)
class AppleRow:
    """One parsed CSV row, already in ledger units."""

    txn_id: str
    authorized_date: dt.date
    date: dt.date
    amount_cents: int
    description: str
    merchant: str | None
    pfc_primary: str | None
    pfc_detailed: str | None


@dataclass
class ImportResult:
    """What an import changed."""

    rows: int = 0
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    removed: int = 0
    first: dt.date | None = None
    last: dt.date | None = None
    file_sum_cents: int = 0  # all rows summed: the balance if the file starts at card opening


def _date(value: str, line: int, column: str) -> dt.date:
    try:
        month, day, year = (int(part) for part in value.strip().split("/"))
        return dt.date(year, month, day)
    except (ValueError, TypeError) as exc:
        raise CsvFormatError(f"line {line}: {column} {value!r} isn't MM/DD/YYYY") from exc


def _pfc(kind: str, category: str) -> tuple[str | None, str | None]:
    if kind == "Payment":
        return PAYMENT_PFC
    if kind == "Interest":
        return ("BANK_FEES", "BANK_FEES_INTEREST_CHARGE")
    if kind in ("Purchase", "Installment"):
        return CATEGORY_PFC.get(category, (None, None))
    return (None, None)  # Credit (refund) / Debit (Daily Cash adjustment): no label


def _text(value: str | None, limit: int) -> str | None:
    text = " ".join((value or "").split())  # collapses newlines/tabs too
    return text[:limit] or None


def _txn_id(authorized: dt.date, cents: int, description: str, n: int) -> str:
    digest = hashlib.sha256(f"{authorized}|{cents}|{description}|{n}".encode()).hexdigest()
    return f"{KEY}:{digest[:40]}"


def parse_rows(records: Iterable[dict[str, str]]) -> list[AppleRow]:
    """Validate and convert CSV records (as ``csv.DictReader`` yields them)."""
    seen: Counter[tuple[dt.date, int, str]] = Counter()
    rows: list[AppleRow] = []
    for line, rec in enumerate(records, start=2):  # line 1 is the header
        kind = (rec.get("Type") or "").strip()
        if kind not in KNOWN_TYPES:
            raise CsvFormatError(f"line {line}: unknown Type {kind!r}")
        authorized = _date(rec.get("Transaction Date") or "", line, "Transaction Date")
        cleared = (rec.get("Clearing Date") or "").strip()
        posted = _date(cleared, line, "Clearing Date") if cleared else authorized
        try:
            cents = to_cents((rec.get(AMOUNT_COLUMN) or "").replace(",", "").strip())
        except ValueError as exc:
            raise CsvFormatError(f"line {line}: bad amount") from exc
        if cents is None:
            raise CsvFormatError(f"line {line}: missing amount")
        description = _text(rec.get("Description"), 500) or ""
        key = (authorized, cents, description)
        seen[key] += 1
        primary, detailed = _pfc(kind, (rec.get("Category") or "").strip())
        rows.append(
            AppleRow(
                txn_id=_txn_id(authorized, cents, description, seen[key]),
                authorized_date=authorized,
                date=posted,
                amount_cents=cents,
                description=description,
                merchant=_text(rec.get("Merchant"), 200),
                pfc_primary=primary,
                pfc_detailed=detailed,
            )
        )
    return rows


def read_file(path: Path) -> list[AppleRow]:
    """Parse an Apple Card CSV export. Raises ``CsvFormatError`` on anything unexpected."""
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        missing = [c for c in REQUIRED if c not in (reader.fieldnames or [])]
        if missing:
            raise CsvFormatError(
                f"not an Apple Card export: missing column(s) {', '.join(missing)}"
            )
        return parse_rows(reader)


def _get_or_create_account(session: Session, env: PlaidEnv) -> Account:
    account = session.scalar(select(Account).where(Account.plaid_account_id == ACCOUNT_ID))
    if account is not None:
        return account
    inst = session.scalar(select(Institution).where(Institution.plaid_institution_id == KEY))
    if inst is None:
        inst = Institution(plaid_institution_id=KEY, name=INSTITUTION_NAME)
        session.add(inst)
        session.flush()
    item = Item(
        institution_id=inst.id,
        plaid_item_id=KEY,
        plaid_env=env.value,
        source="csv",
        status="ok",
        products=["csv"],
    )
    session.add(item)
    session.flush()
    account = Account(
        item_id=item.id,
        plaid_account_id=ACCOUNT_ID,
        name=INSTITUTION_NAME,
        type="credit",
        subtype="credit card",
    )
    session.add(account)
    session.flush()
    return account


def _fields(row: AppleRow) -> dict[str, Any]:
    return {
        "date": row.date,
        "authorized_date": row.authorized_date,
        "amount_cents": row.amount_cents,
        "iso_currency": "USD",
        "merchant_name": row.merchant,
        "raw_name": row.description,
        "plaid_pfc_primary": row.pfc_primary,
        "plaid_pfc_detailed": row.pfc_detailed,
        "payment_channel": None,
        "pending": False,
        "pending_transaction_id": None,
    }


def import_rows(
    session: Session,
    rows: list[AppleRow],
    *,
    env: PlaidEnv,
    now: dt.datetime,
    balance_cents: int | None = None,
    today: dt.date | None = None,
) -> ImportResult:
    """Upsert ``rows`` into the Apple Card account. The caller runs ledger rules and commits."""
    result = ImportResult(rows=len(rows), file_sum_cents=sum(r.amount_cents for r in rows))
    account = _get_or_create_account(session, env)
    existing = {
        t.plaid_transaction_id: t
        for t in session.scalars(select(Transaction).where(Transaction.account_id == account.id))
    }
    for row in rows:
        fields = _fields(row)
        txn = existing.get(row.txn_id)
        if txn is None:
            txn = Transaction(account_id=account.id, plaid_transaction_id=row.txn_id, **fields)
            session.add(txn)
            result.added += 1
            continue
        changed = txn.removed_at is not None or any(getattr(txn, k) != v for k, v in fields.items())
        if changed:
            for k, v in fields.items():
                setattr(txn, k, v)
            txn.removed_at = None
            txn.kind = txn.bucket = None  # ledger rules re-derive them
            result.updated += 1
        else:
            result.unchanged += 1

    if rows:
        result.first = min(r.authorized_date for r in rows)
        result.last = max(r.authorized_date for r in rows)
        in_file = {r.txn_id for r in rows}
        for txn_id, txn in existing.items():
            when = txn.authorized_date or txn.date
            if (
                txn_id not in in_file
                and txn.removed_at is None
                and result.first <= when <= result.last
            ):
                txn.removed_at = now
                result.removed += 1

    if balance_cents is not None:
        day = today or now.date()
        snap = session.get(BalanceSnapshot, (account.id, day))
        if snap is None:
            session.add(
                BalanceSnapshot(account_id=account.id, date=day, current_cents=balance_cents)
            )
        else:
            snap.current_cents = balance_cents

    item = session.get_one(Item, account.item_id)
    item.last_synced_at = now
    item.status = "ok"
    item.last_error = None
    session.flush()
    return result
