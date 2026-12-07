"""Daily balance snapshots (one row per account per owner-local day).

Each sync upserts today's row, so the last sync of the day wins. Balances are
Plaid's cached ones from ``/accounts/get`` (free; refreshed whenever Plaid
polls the bank, the same schedule transactions arrive on), never the billed
real-time ``/accounts/balance/get``. Plaid's sign conventions are kept:
depository ``current`` is money you have; credit/loan ``current`` is money owed.
"""

from __future__ import annotations

import datetime as dt

from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import Account, BalanceSnapshot
from sync.mapping import account_fields, balance_fields
from sync.plaid_client import PlaidClient


def snapshot_balances(
    session: Session, plaid: PlaidClient, token: SecretStr, item_id: int, day: dt.date
) -> int:
    """Fetch the Item's (cached) balances and upsert ``day``'s snapshot rows.

    Returns the number of accounts snapshotted. New accounts are created.
    The caller commits.
    """
    accounts = plaid.get_accounts(token)
    known = {
        a.plaid_account_id: a
        for a in session.scalars(select(Account).where(Account.item_id == item_id))
    }
    count = 0
    for acct in accounts:
        fields = account_fields(acct)
        row = known.get(fields["plaid_account_id"])
        if row is None:
            row = Account(item_id=item_id, **fields)
            session.add(row)
            session.flush()
            known[row.plaid_account_id] = row
        values = balance_fields(acct)
        snap = session.get(BalanceSnapshot, (row.id, day))
        if snap is None:
            session.add(BalanceSnapshot(account_id=row.id, date=day, **values))
        else:
            for key, value in values.items():
                setattr(snap, key, value)
        count += 1
    session.flush()
    return count
