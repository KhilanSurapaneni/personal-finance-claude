"""Create or refresh an Item's accounts from any Plaid response that lists them."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import Account, Item
from sync.mapping import account_fields


def upsert_accounts(session: Session, item: Item, accounts: Iterable[dict[str, Any]]) -> None:
    """Insert new accounts and refresh names/types of known ones (flushes)."""
    existing = {
        a.plaid_account_id: a
        for a in session.scalars(select(Account).where(Account.item_id == item.id))
    }
    for acct in accounts:
        fields = account_fields(acct)
        row = existing.get(fields["plaid_account_id"])
        if row is None:
            session.add(Account(item_id=item.id, **fields))
        else:
            for key, value in fields.items():
                setattr(row, key, value)
    session.flush()


def account_ids(session: Session, item: Item) -> dict[str, int]:
    """Plaid account id → our account id, for the Item's accounts."""
    return dict(
        session.execute(
            select(Account.plaid_account_id, Account.id).where(Account.item_id == item.id)
        ).all()
    )
