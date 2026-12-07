"""End-to-end against Plaid Sandbox: create, exchange, store, list accounts."""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from common.config import PlaidEnv
from db.models import Account, Item
from sync import secrets
from sync.linking import register_linked_item
from sync.plaid_client import ForbiddenProductError, PlaidClient, PlaidError
from sync.secrets import PlaidCredentials

pytestmark = pytest.mark.integration

FIRST_PLATYPUS = "ins_109508"


@pytest.fixture
def plaid(sandbox_credentials: PlaidCredentials) -> PlaidClient:
    return PlaidClient(PlaidEnv.SANDBOX, sandbox_credentials)


def test_link_token(plaid: PlaidClient) -> None:
    assert plaid.create_link_token("integration-test").startswith("link-sandbox-")


def test_sandbox_item_end_to_end(plaid: PlaidClient, session: Session) -> None:
    public_token = plaid.sandbox_create_public_token(FIRST_PLATYPUS)
    linked = register_linked_item(session, plaid, PlaidEnv.SANDBOX, public_token)

    item = session.get(Item, linked.item_id)
    assert item is not None and item.plaid_item_id
    assert secrets.has_access_token(linked.item_id, PlaidEnv.SANDBOX)
    accounts = session.scalars(select(Account).where(Account.item_id == linked.item_id)).all()
    assert accounts and all(a.mask is None or len(a.mask) <= 4 for a in accounts)
    assert {a.type for a in accounts} <= {"depository", "credit", "loan", "investment", "other"}


def test_bad_public_token_maps_to_plaid_error(plaid: PlaidClient) -> None:
    with pytest.raises(PlaidError) as info:
        plaid.exchange_public_token("public-sandbox-00000000-0000-0000-0000-000000000000")
    assert info.value.error_code in {"INVALID_PUBLIC_TOKEN", "INVALID_INPUT"}


def test_money_movement_refused_locally(plaid: PlaidClient) -> None:
    with pytest.raises(ForbiddenProductError):
        plaid.sandbox_create_public_token(FIRST_PLATYPUS, products=["transfer"])
