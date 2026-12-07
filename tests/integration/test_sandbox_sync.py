"""Sync a fresh Plaid Sandbox Item end to end into a temporary database."""

from __future__ import annotations

import time

import pytest
from sqlalchemy import Engine, func, select, text

from common.config import PlaidEnv
from db.models import BalanceSnapshot, Item, Transaction
from db.session import make_session_factory
from sync.linking import register_linked_item
from sync.plaid_client import PlaidClient
from sync.secrets import PlaidCredentials
from sync.worker import sync_item

pytestmark = pytest.mark.integration


def test_sandbox_item_syncs_transactions_and_balances(
    sandbox_credentials: PlaidCredentials, engine: Engine
) -> None:
    plaid = PlaidClient(PlaidEnv.SANDBOX, sandbox_credentials)
    factory = make_session_factory(engine)
    with factory() as s:
        item_id = register_linked_item(
            s, plaid, PlaidEnv.SANDBOX, plaid.sandbox_create_public_token("ins_109508")
        ).item_id

    # Sandbox needs a few seconds to prepare history; keep syncing until it lands.
    added = 0
    for _ in range(10):
        result = sync_item(factory, plaid, PlaidEnv.SANDBOX, item_id)
        assert result.error is None, result.error
        added += result.added
        if added and result.update_status == "HISTORICAL_UPDATE_COMPLETE":
            break
        time.sleep(3)
    assert added > 0

    with factory() as s:
        n_txn = s.scalar(select(func.count()).select_from(Transaction))
        n_snap = s.scalar(select(func.count()).select_from(BalanceSnapshot))
        ledger = s.scalar(text("SELECT COUNT(*) FROM v_ledger"))
    assert n_txn == added and n_snap and n_snap > 0 and ledger and ledger > 0


def test_sandbox_login_required_marks_item_and_update_token_works(
    sandbox_credentials: PlaidCredentials, engine: Engine
) -> None:
    """Real Plaid: a broken login flags the Item, and update mode accepts its token."""
    from sync import secrets

    plaid = PlaidClient(PlaidEnv.SANDBOX, sandbox_credentials)
    factory = make_session_factory(engine)
    with factory() as s:
        item_id = register_linked_item(
            s, plaid, PlaidEnv.SANDBOX, plaid.sandbox_create_public_token("ins_109508")
        ).item_id
    token = secrets.get_access_token(item_id, PlaidEnv.SANDBOX)
    plaid.sandbox_reset_login(token)

    result = sync_item(factory, plaid, PlaidEnv.SANDBOX, item_id, balances=False)
    assert result.error == "ITEM_LOGIN_REQUIRED"
    with factory() as s:
        item = s.get_one(Item, item_id)
        assert (item.status, item.last_error) == ("needs_attention", "ITEM_LOGIN_REQUIRED")

    link_token = plaid.create_update_link_token("owner", token, account_selection=True)
    assert link_token.startswith("link-sandbox-")
