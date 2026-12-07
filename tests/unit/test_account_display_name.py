"""Owner-chosen account names: shown everywhere, never overwritten by a sync."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from db import session as db_session
from db.migrate import ensure_views
from db.models import Account, Item
from db.queries import status
from sync import cli
from sync.accounts import upsert_accounts
from tests import factories as f


@pytest.fixture
def venmo(
    session: Session, migrated_url: str, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Account]:
    ensure_views(migrated_url)
    acct = f.account(session, name="Personal Profile", mask=None)
    f.txn(session, acct, 2500, "2026-12-01")
    session.commit()
    monkeypatch.setenv("DATABASE_URL", migrated_url)
    db_session.get_engine.cache_clear()
    yield acct
    db_session.get_engine.cache_clear()


def run(*args: str) -> object:
    return CliRunner().invoke(cli.app, ["accounts", *args])


def shown_names(session: Session) -> tuple[str, str]:
    session.expire_all()
    ledger = session.execute(text("SELECT account_name FROM v_ledger_all")).scalar_one()
    (acct,) = status.accounts(session)
    return ledger, acct["name"]


def test_rename_shows_everywhere_and_clear_restores(venmo: Account, session: Session) -> None:
    result = run("rename", str(venmo.id), "  Venmo  ")
    assert result.exit_code == 0, result.output  # type: ignore[attr-defined]
    assert "'Personal Profile' → 'Venmo'" in result.output  # type: ignore[attr-defined]
    assert shown_names(session) == ("Venmo", "Venmo")
    listing = run("list").output  # type: ignore[attr-defined]
    assert "Venmo" in listing and "Personal Profile" in listing  # Plaid's name still shown

    assert run("rename", str(venmo.id), "--clear").exit_code == 0  # type: ignore[attr-defined]
    assert shown_names(session) == ("Personal Profile", "Personal Profile")


@pytest.mark.parametrize(
    "args",
    [
        ["rename", "1"],  # neither a name nor --clear
        ["rename", "1", "Venmo", "--clear"],  # both
        ["rename", "1", "   "],
        ["rename", "1", "x" * 61],
        ["rename", "1", "bad\x07name"],
    ],
)
def test_rename_rejects_bad_input(venmo: Account, session: Session, args: list[str]) -> None:
    assert run(*args).exit_code != 0  # type: ignore[attr-defined]
    session.expire_all()
    assert session.get_one(Account, venmo.id).display_name is None


def test_unknown_account(venmo: Account) -> None:
    result = run("rename", "999", "Venmo")
    assert result.exit_code == 1 and "No account 999" in result.output  # type: ignore[attr-defined]


def test_sync_never_overwrites_the_owner_name(venmo: Account, session: Session) -> None:
    venmo.display_name = "Venmo"
    session.commit()
    item = session.get_one(Item, venmo.item_id)
    upsert_accounts(
        session,
        item,
        [
            {
                "account_id": venmo.plaid_account_id,
                "name": "Personal Profile (renamed by Plaid)",
                "type": "depository",
                "subtype": "checking",
            }
        ],
    )
    session.commit()
    session.expire_all()
    acct = session.get_one(Account, venmo.id)
    assert acct.display_name == "Venmo" and acct.name == "Personal Profile (renamed by Plaid)"
