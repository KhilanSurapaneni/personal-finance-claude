"""Integration fixtures: real Plaid Sandbox credentials.

Looked up from PLAID_SANDBOX_CLIENT_ID / PLAID_SANDBOX_SECRET (CI) or, locally,
read-only from the real Keychain. Tests skip if neither is available (forks,
CI runners with no OS keyring). New
access tokens created by these tests go to the in-memory test keyring.
"""

from __future__ import annotations

import os

import pytest
from keyring.errors import KeyringError
from pydantic import SecretStr

from sync.secrets import PlaidCredentials
from tests.conftest import REAL_KEYRING

SERVICE = "personal-finance.plaid.sandbox"


@pytest.fixture(scope="session")
def sandbox_credentials() -> PlaidCredentials:
    cid = os.environ.get("PLAID_SANDBOX_CLIENT_ID")
    sec = os.environ.get("PLAID_SANDBOX_SECRET")
    if not (cid and sec):
        try:
            cid = REAL_KEYRING.get_password(SERVICE, "client_id")
            sec = REAL_KEYRING.get_password(SERVICE, "secret")
        except KeyringError:  # no OS keyring here (e.g. a Linux CI runner)
            cid = sec = None
    if not (cid and sec):
        pytest.skip("no Plaid Sandbox credentials available")
    return PlaidCredentials(client_id=SecretStr(cid), secret=SecretStr(sec))
