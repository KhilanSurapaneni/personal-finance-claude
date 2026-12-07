"""Tiny builders for ledger rows in tests. Amounts are cents; + = money out."""

from __future__ import annotations

import datetime as dt
import re
from itertools import count
from typing import Any

from sqlalchemy.orm import Session

from db.models import Account, BalanceSnapshot, Institution, Item, Transaction

_ids = count(1)


# Access tokens and the Plaid-style IDs these factories and the eval fixture
# create ("item_3", "inv_001"); API responses must never contain them.
PLAID_ID = re.compile(r"access-(sandbox|production)-|\b(item|acct|ins|txn|inv|sec)_\d")


def _uid(prefix: str) -> str:
    return f"{prefix}_{next(_ids)}"


def account(
    session: Session, *, type: str = "depository", name: str = "Checking", **kw: Any
) -> Account:
    inst = Institution(plaid_institution_id=_uid("ins"), name="Test Bank")
    session.add(inst)
    session.flush()
    item = Item(institution_id=inst.id, plaid_item_id=_uid("item"), plaid_env="sandbox")
    session.add(item)
    session.flush()
    acct = Account(
        item_id=item.id,
        plaid_account_id=_uid("acct"),
        name=name,
        type=type,
        mask=kw.pop("mask", "1234"),
        **kw,
    )
    session.add(acct)
    session.flush()
    return acct


def txn(
    session: Session,
    acct: Account,
    amount_cents: int,
    on: dt.date | str,
    *,
    merchant: str | None = "Coffee Shop",
    **kw: Any,
) -> Transaction:
    t = Transaction(
        account_id=acct.id,
        plaid_transaction_id=kw.pop("plaid_transaction_id", _uid("txn")),
        date=dt.date.fromisoformat(on) if isinstance(on, str) else on,
        amount_cents=amount_cents,
        merchant_name=merchant,
        **kw,
    )
    session.add(t)
    session.flush()
    return t


def snapshot(session: Session, acct: Account, on: str, current_cents: int) -> BalanceSnapshot:
    s = BalanceSnapshot(
        account_id=acct.id, date=dt.date.fromisoformat(on), current_cents=current_cents
    )
    session.add(s)
    session.flush()
    return s
