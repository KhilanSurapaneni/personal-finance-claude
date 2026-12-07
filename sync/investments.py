"""Holdings and investment transactions for Items linked with Investments (§2 Phase 3).

Runs inside the Item's sync transaction (``sync.worker``), after transactions:

- **Holdings** (``/investments/holdings/get``): today's positions replace any
  rows already stored for today, so a position sold since the last sync
  disappears. Earlier days are kept as history.
- **Investment transactions** (``/investments/transactions/get``): the whole
  2-year history the first time, then the last ``RECENT_DAYS`` days on every
  sync (Plaid can revise recent ones). Upserted by Plaid's id.
- **Securities** are upserted from both responses.

Right after linking Plaid may answer ``PRODUCT_NOT_READY`` while it pulls the
data; that is reported, not treated as a failure, and the next sync fills it in.
"""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass
from typing import Any

from pydantic import SecretStr
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from db.models import Account, Holding, InvestmentTxn, Item, Security
from sync.accounts import account_ids, upsert_accounts
from sync.mapping import holding_fields, investment_txn_fields, security_fields
from sync.plaid_client import HISTORY_DAYS, PlaidClient, PlaidError

log = logging.getLogger(__name__)

RECENT_DAYS = 30
NOT_READY = "PRODUCT_NOT_READY"


@dataclass
class InvestmentResult:
    """What one investments sync did (no secrets)."""

    holdings: int = 0
    transactions_added: int = 0
    transactions_updated: int = 0
    not_ready: bool = False


def _upsert_securities(session: Session, rows: list[dict[str, Any]]) -> dict[str, int]:
    """Plaid security id → our id, inserting or refreshing the given securities."""
    fields = [security_fields(r) for r in rows]
    plaid_ids = [f["plaid_security_id"] for f in fields]
    known = {
        s.plaid_security_id: s
        for s in session.scalars(select(Security).where(Security.plaid_security_id.in_(plaid_ids)))
    }
    for f in fields:
        row = known.get(f["plaid_security_id"])
        if row is None:
            row = Security(**f)
            session.add(row)
            known[row.plaid_security_id] = row
        else:
            for key, value in f.items():
                setattr(row, key, value)
    session.flush()
    return {k: v.id for k, v in known.items()}


def _holdings(
    session: Session, plaid: PlaidClient, token: SecretStr, item: Item, day: dt.date
) -> int:
    data = plaid.get_holdings(token)
    log.info(
        "Holdings for item %s: Plaid sent %d accounts, %d securities, %d positions (request_id %s)",
        item.id,
        len(data.accounts),
        len(data.securities),
        len(data.holdings),
        data.request_id,
    )
    upsert_accounts(session, item, data.accounts)
    accounts = account_ids(session, item)
    securities = _upsert_securities(session, data.securities)

    # Same account + security can appear more than once (lots): add them up.
    merged: dict[tuple[int, int], dict[str, Any]] = {}
    for h in data.holdings:
        key = (accounts[str(h["account_id"])], securities[str(h["security_id"])])
        f = holding_fields(h)
        if key in merged:
            m = merged[key]
            m["quantity"] += f["quantity"]
            m["value_cents"] += f["value_cents"]
            if m["cost_basis_cents"] is None or f["cost_basis_cents"] is None:
                m["cost_basis_cents"] = None  # unknown for part of it: unknown
            else:
                m["cost_basis_cents"] += f["cost_basis_cents"]
        else:
            merged[key] = f

    reported = [accounts[str(a["account_id"])] for a in data.accounts]
    if reported:
        session.execute(
            delete(Holding).where(Holding.account_id.in_(reported), Holding.date == day)
        )
    for (account_id, security_id), f in merged.items():
        session.add(Holding(account_id=account_id, security_id=security_id, date=day, **f))
    session.flush()
    return len(merged)


def _has_history(session: Session, item: Item) -> bool:
    found = session.scalar(
        select(InvestmentTxn.id)
        .join(Account, Account.id == InvestmentTxn.account_id)
        .where(Account.item_id == item.id)
        .limit(1)
    )
    return found is not None


def _transactions(
    session: Session, plaid: PlaidClient, token: SecretStr, item: Item, day: dt.date
) -> tuple[int, int]:
    days = RECENT_DAYS if _has_history(session, item) else HISTORY_DAYS
    data = plaid.get_investment_transactions(token, day - dt.timedelta(days=days), day)
    upsert_accounts(session, item, data.accounts)
    accounts = account_ids(session, item)
    securities = _upsert_securities(session, data.securities)
    fields = [investment_txn_fields(t) for t in data.transactions]
    known = {
        t.plaid_investment_transaction_id: t
        for t in session.scalars(
            select(InvestmentTxn).where(
                InvestmentTxn.plaid_investment_transaction_id.in_(
                    [f["plaid_investment_transaction_id"] for f in fields]
                )
            )
        )
    }
    added = updated = 0
    for raw, f in zip(data.transactions, fields, strict=True):
        account_id = accounts.get(str(raw["account_id"]))
        if account_id is None:
            raise ValueError("investment transaction references an account Plaid did not return")
        sec = raw.get("security_id")
        security_id = securities.get(str(sec)) if sec else None
        row = known.get(f["plaid_investment_transaction_id"])
        if row is None:
            session.add(InvestmentTxn(account_id=account_id, security_id=security_id, **f))
            added += 1
        else:
            row.account_id, row.security_id = account_id, security_id
            for key, value in f.items():
                setattr(row, key, value)
            updated += 1
    session.flush()
    return added, updated


def sync_investments(
    session: Session, plaid: PlaidClient, token: SecretStr, item: Item, day: dt.date
) -> InvestmentResult:
    """Refresh holdings (as of ``day``) and recent investment transactions.

    Raises ``PlaidError`` for anything except "not ready yet". The caller commits.
    """
    result = InvestmentResult()
    try:
        result.holdings = _holdings(session, plaid, token, item, day)
        result.transactions_added, result.transactions_updated = _transactions(
            session, plaid, token, item, day
        )
    except PlaidError as exc:
        if exc.error_code != NOT_READY:
            raise
        log.info("Investments for item %s not ready yet; next sync will fetch them", item.id)
        result.not_ready = True
    return result
