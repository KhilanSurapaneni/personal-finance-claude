import pytest

from common.config import PlaidEnv
from common.redact import REDACTED, redact
from sync import secrets
from tests.conftest import MemoryKeyring

CID = "5f3c2a1b0e9d8c7b6a5f4e3d"  # pragma: allowlist secret
SECRET = "0123456789abcdef0123456789abcd"  # pragma: allowlist secret  # gitleaks:allow
TOKEN = "access-sandbox-de3ce8ef-33f8-452c-a685-8671031fc0f6"


def test_credentials_round_trip_and_hidden_repr() -> None:
    secrets.set_plaid_credentials(CID, SECRET, PlaidEnv.SANDBOX)
    creds = secrets.get_plaid_credentials(PlaidEnv.SANDBOX)
    assert creds.client_id.get_secret_value() == CID
    assert creds.secret.get_secret_value() == SECRET
    assert SECRET not in repr(creds) and CID not in repr(creds)


def test_missing_credentials_raise_helpful_error() -> None:
    with pytest.raises(secrets.MissingSecretError, match="set-plaid --env production"):
        secrets.get_plaid_credentials(PlaidEnv.PRODUCTION)
    assert not secrets.has_plaid_credentials(PlaidEnv.PRODUCTION)


def test_envs_are_isolated() -> None:
    secrets.set_plaid_credentials(CID, SECRET, PlaidEnv.SANDBOX)
    secrets.set_access_token(1, TOKEN, PlaidEnv.SANDBOX)
    assert not secrets.has_plaid_credentials(PlaidEnv.PRODUCTION)
    assert not secrets.has_access_token(1, PlaidEnv.PRODUCTION)
    assert secrets.has_access_token(1, PlaidEnv.SANDBOX)


def test_access_token_lifecycle() -> None:
    secrets.set_access_token(7, TOKEN, PlaidEnv.SANDBOX)
    assert secrets.get_access_token(7, PlaidEnv.SANDBOX).get_secret_value() == TOKEN
    assert secrets.delete_access_token(7, PlaidEnv.SANDBOX) is True
    assert secrets.delete_access_token(7, PlaidEnv.SANDBOX) is False
    with pytest.raises(secrets.MissingSecretError):
        secrets.get_access_token(7, PlaidEnv.SANDBOX)


def test_loaded_values_are_registered_for_redaction(memory_keyring: MemoryKeyring) -> None:
    memory_keyring.store[("personal-finance.plaid.sandbox", "client_id")] = CID
    memory_keyring.store[("personal-finance.plaid.sandbox", "secret")] = SECRET
    secrets.get_plaid_credentials(PlaidEnv.SANDBOX)
    assert redact(f"oops {SECRET} and {CID}") == f"oops {REDACTED} and {REDACTED}"


@pytest.mark.parametrize("bad", ["", " padded ", "trailing\n"])
def test_rejects_empty_or_padded_values(bad: str) -> None:
    with pytest.raises(ValueError):
        secrets.set_access_token(1, bad, PlaidEnv.SANDBOX)


def test_defaults_to_configured_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLAID_ENV", "production")
    from common.config import get_settings

    get_settings.cache_clear()
    try:
        secrets.set_access_token(2, TOKEN)
        assert secrets.has_access_token(2, PlaidEnv.PRODUCTION)
        assert not secrets.has_access_token(2, PlaidEnv.SANDBOX)
    finally:
        get_settings.cache_clear()
