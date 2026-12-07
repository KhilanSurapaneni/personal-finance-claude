"""`sync.cli revoke-all`: dry run by default, typed confirmation, per-Item outcome."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from pydantic import SecretStr
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from common.config import PlaidEnv
from db import session as db_session
from db.models import Institution, Item
from sync import cli, secrets
from sync.plaid_client import PlaidError
from tests import factories as f


class FakeClient:
    def __init__(self, errors: dict[str, PlaidError] | None = None) -> None:
        self.removed: list[str] = []
        self.errors = errors or {}

    def remove_item(self, token: SecretStr) -> None:
        value = token.get_secret_value()
        if value in self.errors:
            raise self.errors[value]
        self.removed.append(value)


@pytest.fixture
def items(
    session: Session, migrated_url: str, monkeypatch: pytest.MonkeyPatch
) -> Iterator[list[int]]:
    ids = []
    for name in ("Chase", "Discover"):
        acct = f.account(session, name=name)
        item = session.get(Item, acct.item_id)
        assert item is not None
        session.get(Institution, item.institution_id).name = name  # type: ignore[union-attr]
        ids.append(item.id)
    session.commit()
    for item_id in ids:
        secrets.set_access_token(item_id, f"access-sandbox-{item_id}", PlaidEnv.SANDBOX)
    monkeypatch.setenv("DATABASE_URL", migrated_url)
    db_session.get_engine.cache_clear()
    yield ids
    db_session.get_engine.cache_clear()


def run(client: FakeClient, monkeypatch: pytest.MonkeyPatch, *args: str, typed: str = "") -> Any:
    monkeypatch.setattr(cli, "_client", lambda env: client)
    return CliRunner().invoke(cli.app, ["revoke-all", *args], input=f"{typed}\n")


def statuses(session: Session, ids: list[int]) -> list[str]:
    session.expire_all()
    return [session.get(Item, i).status for i in ids]  # type: ignore[union-attr]


def test_dry_run_changes_nothing(
    items: list[int], session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = FakeClient()
    result = run(client, monkeypatch)
    assert result.exit_code == 0
    assert "Chase" in result.output and "Dry run" in result.output
    assert client.removed == [] and statuses(session, items) == ["ok", "ok"]


def test_wrong_phrase_cancels(
    items: list[int], session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = FakeClient()
    result = run(client, monkeypatch, "--yes-really", typed="yes")
    assert result.exit_code == 1 and "Cancelled" in result.output
    assert client.removed == [] and secrets.has_access_token(items[0], PlaidEnv.SANDBOX)


def test_revokes_every_item(
    items: list[int], session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = FakeClient()
    result = run(client, monkeypatch, "--yes-really", typed=cli.REVOKE_PHRASE)
    assert result.exit_code == 0, result.output
    assert client.removed == [f"access-sandbox-{i}" for i in items]
    assert statuses(session, items) == ["revoked", "revoked"]
    assert not any(secrets.has_access_token(i, PlaidEnv.SANDBOX) for i in items)
    assert "access-sandbox" not in result.output  # tokens never printed
    again = run(client, monkeypatch)
    assert "No active sandbox Items" in again.output


def test_failure_leaves_item_alone(
    items: list[int], session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = items
    client = FakeClient(
        {
            f"access-sandbox-{first}": PlaidError("API_ERROR", "INTERNAL_SERVER_ERROR"),
            f"access-sandbox-{second}": PlaidError("INVALID_INPUT", "ITEM_NOT_FOUND"),
        }
    )
    result = run(client, monkeypatch, "--yes-really", typed=cli.REVOKE_PHRASE)
    assert result.exit_code == 1 and "FAILED" in result.output
    assert statuses(session, items) == ["ok", "revoked"]  # already gone at Plaid = revoked
    assert secrets.has_access_token(first, PlaidEnv.SANDBOX)
