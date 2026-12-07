"""Plaid credentials and access tokens in the secret store (CLAUDE.md §7.1).

- ``SECRETS_BACKEND=keyring`` (default): the OS secret store via ``keyring``
  (the macOS Keychain). ``SECRETS_BACKEND=file``: ``SECRETS_FILE``, a JSON file
  encrypted with sops + age, or a plain owner-only file (``sync.secret_file``).
  Callers don't change; ``export_entries``/``import_entries`` move everything
  between backends (``sync.cli secrets export/import``).
- Entries are namespaced by Plaid environment, so sandbox and production values
  can never be mixed up.
- Values come back as ``SecretStr`` (repr shows ``**********``) and are registered
  with the log redactor the moment they are read or written.
- **Only the sync process may import this module.** A test enforces that
  ``mcp_server`` (and ``db``/``common``) never do.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Protocol

import keyring
from keyring.errors import PasswordDeleteError
from pydantic import SecretStr

from common.config import PlaidEnv, SecretsBackend, Settings, get_settings
from common.redact import register_secret
from sync.secret_file import Entries, SecretFile

APP = "personal-finance"


class MissingSecretError(RuntimeError):
    """A required secret is not in the secret store."""


@dataclass(frozen=True)
class PlaidCredentials:
    """Plaid API credentials for one environment."""

    client_id: SecretStr
    secret: SecretStr


def _env(env: PlaidEnv | None) -> PlaidEnv:
    return env or get_settings().plaid_env


def _cred_service(env: PlaidEnv) -> str:
    return f"{APP}.plaid.{env.value}"


def _token_service(env: PlaidEnv) -> str:
    return f"{APP}.plaid.{env.value}.access-tokens"


def _token_user(item_id: int) -> str:
    return f"item:{item_id}"


class Store(Protocol):
    """What a secret store needs: keyring's three calls (delete returns found)."""

    def get_password(self, service: str, user: str) -> str | None: ...
    def set_password(self, service: str, user: str, value: str) -> None: ...
    def delete_password(self, service: str, user: str) -> bool: ...


class KeyringStore:
    """The OS secret store through ``keyring``."""

    def get_password(self, service: str, user: str) -> str | None:
        return keyring.get_password(service, user)

    def set_password(self, service: str, user: str, value: str) -> None:
        keyring.set_password(service, user, value)

    def delete_password(self, service: str, user: str) -> bool:
        try:
            keyring.delete_password(service, user)
        except PasswordDeleteError:
            return False
        return True


def _store_settings() -> Settings:
    # A fresh Settings(), not the cached get_settings(): touching a secret must
    # never freeze the rest of the process settings (e.g. DATABASE_URL) early.
    return Settings()


def store() -> Store:
    """The configured secret store."""
    s = _store_settings()
    if s.secrets_backend is SecretsBackend.FILE:
        return SecretFile(s.secrets_file, s.secrets_age_recipients)
    return KeyringStore()


def store_label() -> str:
    """Where secrets go, for messages (never a value)."""
    s = _store_settings()
    if s.secrets_backend is SecretsBackend.FILE:
        return f"the secrets file ({s.secrets_file})"
    return "the Keychain"


def _get(service: str, user: str) -> SecretStr | None:
    value = store().get_password(service, user)
    if value is None:
        return None
    register_secret(value)
    return SecretStr(value)


def _set(service: str, user: str, value: str) -> None:
    if not value or value != value.strip():
        raise ValueError("secret is empty or has surrounding whitespace")
    register_secret(value)
    store().set_password(service, user, value)


# ------------------------------------------------------------------ credentials


def set_plaid_credentials(client_id: str, secret: str, env: PlaidEnv | None = None) -> None:
    """Store Plaid client_id and secret for ``env``."""
    e = _env(env)
    _set(_cred_service(e), "client_id", client_id)
    _set(_cred_service(e), "secret", secret)


def get_plaid_credentials(env: PlaidEnv | None = None) -> PlaidCredentials:
    """Load Plaid credentials for ``env``; raise ``MissingSecretError`` if absent."""
    e = _env(env)
    client_id = _get(_cred_service(e), "client_id")
    secret = _get(_cred_service(e), "secret")
    if client_id is None or secret is None:
        raise MissingSecretError(
            f"Plaid {e.value} credentials not set. "
            f"Run: uv run python -m sync.cli secrets set-plaid --env {e.value}"
        )
    return PlaidCredentials(client_id=client_id, secret=secret)


def has_plaid_credentials(env: PlaidEnv | None = None) -> bool:
    """True if both Plaid credentials exist for ``env`` (values are not returned)."""
    try:
        get_plaid_credentials(env)
    except MissingSecretError:
        return False
    return True


# ------------------------------------------------------------------ access tokens


def set_access_token(item_id: int, access_token: str, env: PlaidEnv | None = None) -> None:
    """Persist an Item's access token. Call immediately after the token exchange."""
    _set(_token_service(_env(env)), _token_user(item_id), access_token)


def get_access_token(item_id: int, env: PlaidEnv | None = None) -> SecretStr:
    """Load an Item's access token; raise ``MissingSecretError`` if absent."""
    e = _env(env)
    token = _get(_token_service(e), _token_user(item_id))
    if token is None:
        raise MissingSecretError(f"No {e.value} access token stored for item {item_id}")
    return token


def has_access_token(item_id: int, env: PlaidEnv | None = None) -> bool:
    """True if an access token exists for the Item (the value is not returned)."""
    return store().get_password(_token_service(_env(env)), _token_user(item_id)) is not None


def delete_access_token(item_id: int, env: PlaidEnv | None = None) -> bool:
    """Delete an Item's access token. Returns False if there was none."""
    return store().delete_password(_token_service(_env(env)), _token_user(item_id))


# ------------------------------------------------------------------ moving stores

_TOKEN_USER = re.compile(r"^item:\d+$")


@dataclass(frozen=True)
class MoveCounts:
    """What an export or import moved (counts only)."""

    credentials: int
    access_tokens: int


def _count(entries: Mapping[str, Mapping[str, str]]) -> MoveCounts:
    creds = sum(len(u) for s, u in entries.items() if not s.endswith(".access-tokens"))
    tokens = sum(len(u) for s, u in entries.items() if s.endswith(".access-tokens"))
    return MoveCounts(creds, tokens)


def export_entries(envs: Iterable[PlaidEnv], item_ids: Iterable[int]) -> Entries:
    """Every stored credential for ``envs`` and token for ``item_ids``, from this store.

    A store can't be listed (the Keychain has no "list"), so tokens are looked
    up by the Item ids the caller knows from the database. Values are
    registered with the redactor as they are read.
    """
    ids = sorted(set(item_ids))
    out: Entries = {}
    for e in envs:
        for user in ("client_id", "secret"):
            value = _get(_cred_service(e), user)
            if value is not None:
                out.setdefault(_cred_service(e), {})[user] = value.get_secret_value()
        for item_id in ids:
            token = _get(_token_service(e), _token_user(item_id))
            if token is not None:
                out.setdefault(_token_service(e), {})[_token_user(item_id)] = (
                    token.get_secret_value()
                )
    return out


def _check_names(entries: Mapping[str, Mapping[str, str]]) -> None:
    known = {_cred_service(e): {"client_id", "secret"} for e in PlaidEnv}
    tokens = {_token_service(e) for e in PlaidEnv}
    for service, users in entries.items():
        for user in users:
            ok = (service in known and user in known[service]) or (
                service in tokens and _TOKEN_USER.match(user)
            )
            if not ok:
                raise ValueError(f"unexpected secret name {service} / {user}")


def import_entries(
    entries: Mapping[str, Mapping[str, str]], *, replace: bool = False
) -> MoveCounts:
    """Write ``entries`` (from ``export_entries`` or a secrets file) into this store.

    Existing values are kept unless ``replace``; returns what was written.
    """
    _check_names(entries)
    target = store()
    current: Entries = target.read() if isinstance(target, SecretFile) else {}
    written: Entries = {}
    for service, users in entries.items():
        for user, value in users.items():
            if isinstance(target, SecretFile):
                exists = user in current.get(service, {})
            else:
                exists = target.get_password(service, user) is not None
            if exists and not replace:
                continue
            if not value or value != value.strip():
                raise ValueError(
                    f"secret {service} / {user} is empty or has surrounding whitespace"
                )
            register_secret(value)
            written.setdefault(service, {})[user] = value
    if isinstance(target, SecretFile):
        if written:  # one rewrite (and one sops run) for the whole import
            for service, users in written.items():
                current.setdefault(service, {}).update(users)
            target.write(current)
    else:
        for service, users in written.items():
            for user, value in users.items():
                target.set_password(service, user, value)
    return _count(written)


def count_entries(entries: Mapping[str, Mapping[str, str]]) -> MoveCounts:
    """How many credentials and tokens ``entries`` holds."""
    return _count(entries)
