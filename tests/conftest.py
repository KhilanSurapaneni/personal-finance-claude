"""Shared fixtures: a freshly migrated SQLite database per test."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import keyring
import pytest
from alembic import command
from alembic.config import Config
from keyring.backend import KeyringBackend
from keyring.errors import PasswordDeleteError
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from common import config, ledger_rules
from common.redact import forget_secrets
from db.migrate import alembic_config as _alembic_config
from db.session import make_engine, make_session_factory

REPO_ROOT = Path(__file__).resolve().parents[1]

# Tests never read the developer's .env (it may say PLAID_ENV=production) or
# app settings from the shell. Each test sees pure defaults unless it sets them.
config.Settings.model_config["env_file"] = None
APP_SETTING_VARS = (
    "APP_MODE",
    "PLAID_ENV",
    "DATABASE_URL",
    "TZ",
    "DEV_SQL_TOOL",
    "PLAID_ITEM_CAP",
    "ENABLE_CATEGORIES",
    "MCP_TOKEN",
    "CF_ACCESS_TEAM_DOMAIN",
    "CF_ACCESS_AUD",
    "MCP_ALLOWED_EMAILS",
    "MCP_PUBLIC_HOST",
    "MCP_RATE_LIMIT_PER_MIN",
    "LEDGER_RULES_FILE",
    "SECRETS_BACKEND",
    "SECRETS_FILE",
    "SECRETS_AGE_RECIPIENTS",
)


@pytest.fixture(autouse=True, scope="session")
def away_from_real_databases(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Run every test from an empty folder, so a default relative database URL
    (``sqlite:///finance.db``, ``sandbox.db``) can never reach the repo's files."""
    previous = Path.cwd()
    os.chdir(tmp_path_factory.mktemp("cwd"))
    yield
    os.chdir(previous)


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in APP_SETTING_VARS:
        monkeypatch.delenv(name, raising=False)
    config.get_settings.cache_clear()
    ledger_rules._configured.cache_clear()
    yield
    config.get_settings.cache_clear()
    ledger_rules._configured.cache_clear()


# The OS keyring as it was before any test swapped it out. Only integration
# tests read from it (to find Sandbox credentials); nothing ever writes to it.
REAL_KEYRING = keyring.get_keyring()


def alembic_config(url: str) -> Config:
    return _alembic_config(url)


@pytest.fixture
def db_url(tmp_path: Path) -> str:
    return f"sqlite:///{tmp_path / 'test.db'}"


@pytest.fixture
def migrated_url(db_url: str) -> str:
    command.upgrade(alembic_config(db_url), "head")
    return db_url


@pytest.fixture
def engine(migrated_url: str) -> Iterator[Engine]:
    eng = make_engine(migrated_url)
    yield eng
    eng.dispose()


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with make_session_factory(engine)() as s:
        yield s


class MemoryKeyring(KeyringBackend):
    """In-memory keyring so tests never read or write the real Keychain."""

    priority = 1  # type: ignore[assignment]

    def __init__(self) -> None:
        super().__init__()
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.store[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        if self.store.pop((service, username), None) is None:
            raise PasswordDeleteError(username)


@pytest.fixture(autouse=True)
def memory_keyring() -> Iterator[MemoryKeyring]:
    previous = keyring.get_keyring()
    backend = MemoryKeyring()
    keyring.set_keyring(backend)
    yield backend
    keyring.set_keyring(previous)
    forget_secrets()
