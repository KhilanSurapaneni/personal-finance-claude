"""Connection health (CLAUDE.md §2 Phase 3): data-quality notes, Link update mode, `relink`.

The rule that matters most: repairing a connection never creates a new Item.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from common.config import PlaidEnv
from db import session as db_session
from db.migrate import ensure_views
from db.models import Item
from db.queries import status
from db.session import make_session_factory
from sync import cli, secrets
from sync import plaid_client as pc
from sync.link_app import RepairTarget, create_app
from sync.linking import register_linked_item
from tests import factories as f
from tests.fakes import TOKEN, FakePlaid

NOW = dt.datetime(2026, 12, 4, 18, 0, tzinfo=dt.UTC)
PORT = 8611
SESSION = "test-session-token"
HOST = {"host": f"127.0.0.1:{PORT}"}
AUTH = {**HOST, "X-Link-Session": SESSION}


def test_gone_codes_agree_between_sync_and_queries() -> None:
    """db.queries can't import the Plaid client (boundary), so the set is copied."""
    assert status.GONE_CODES == pc.GONE_CODES
    assert not (pc.GONE_CODES & pc.REAUTH_CODES)


# --- what Claude is told ----------------------------------------------------------


@pytest.fixture
def bank(session: Session, migrated_url: str) -> Item:
    ensure_views(migrated_url)
    item = session.get_one(Item, f.account(session).item_id)
    item.last_synced_at = NOW - dt.timedelta(hours=1)
    session.commit()
    return item


def notes(session: Session) -> str:
    session.commit()
    return "\n".join(status.data_quality(session, NOW))


def test_healthy_item_has_no_notes(session: Session, bank: Item) -> None:
    assert notes(session) == ""


def test_needs_attention_note_says_how_to_fix(session: Session, bank: Item) -> None:
    bank.status, bank.last_error = "needs_attention", "ITEM_LOGIN_REQUIRED"
    text = notes(session)
    assert "Test Bank needs the owner to sign in again (ITEM_LOGIN_REQUIRED)" in text
    assert f"sync.cli relink {bank.id}" in text


def test_gone_item_note_does_not_suggest_relink(session: Session, bank: Item) -> None:
    bank.status, bank.last_error = "needs_attention", "ITEM_NOT_FOUND"
    text = notes(session)
    assert "no longer exists at Plaid" in text and "relink" not in text


def test_temporary_failure_is_mentioned(session: Session, bank: Item) -> None:
    bank.last_error = "INSTITUTION_DOWN"
    assert "last sync attempt failed (INSTITUTION_DOWN)" in notes(session)


@pytest.mark.parametrize(("days", "warned"), [(3, True), (14, True), (15, False), (200, False)])
def test_consent_expiry_warning(session: Session, bank: Item, days: int, warned: bool) -> None:
    bank.consent_expires_at = NOW + dt.timedelta(days=days)
    text = notes(session)
    assert ("consent expires on" in text) is warned
    if warned:
        assert f"sync.cli relink {bank.id}" in text


# --- the Link page in repair mode -----------------------------------------------------


@pytest.fixture
def plaid() -> FakePlaid:
    return FakePlaid()


def repair_client(
    session: Session, plaid: FakePlaid, done: list[bool], *, accounts: bool = False
) -> TestClient:
    target = RepairTarget(
        item_id=1,
        institution="Chase </script>",
        access_token=SecretStr(TOKEN),
        account_selection=accounts,
        on_done=lambda: done.append(True),
    )
    app = create_app(
        plaid,  # type: ignore[arg-type]
        make_session_factory(session.get_bind()),  # type: ignore[arg-type]
        PlaidEnv.SANDBOX,
        port=PORT,
        session_token=SESSION,
        repair=target,
    )
    return TestClient(app, base_url=f"http://127.0.0.1:{PORT}")


@pytest.mark.parametrize("accounts", [False, True])
def test_repair_page_asks_plaid_for_an_update_mode_token(
    session: Session, plaid: FakePlaid, accounts: bool
) -> None:
    with repair_client(session, plaid, [], accounts=accounts) as c:
        r = c.post("/link/token", headers=AUTH)
    assert r.status_code == 200 and r.json()["link_token"] == "link-sandbox-update-token"
    assert plaid.update_tokens == [{"access_token": TOKEN, "accounts": accounts}]
    assert "create_link_token" not in plaid.calls
    assert TOKEN not in r.text


def test_repair_page_never_exchanges_a_public_token(session: Session, plaid: FakePlaid) -> None:
    with repair_client(session, plaid, []) as c:
        r = c.post("/link/exchange", headers=AUTH, json={"public_token": "public-sandbox-abcdef"})
    assert r.status_code == 409
    assert "exchange_public_token" not in plaid.calls


def test_repaired_callback_needs_the_session_and_stops_the_server(
    session: Session, plaid: FakePlaid
) -> None:
    done: list[bool] = []
    with repair_client(session, plaid, done) as c:
        assert c.post("/link/repaired", headers=HOST).status_code == 403
        assert done == [] and not c.app.state.repaired  # type: ignore[attr-defined]
        r = c.post("/link/repaired", headers=AUTH)
        assert r.status_code == 200 and c.app.state.repaired  # type: ignore[attr-defined]
    assert done == [True]


def test_institution_name_is_escaped_in_the_page(session: Session, plaid: FakePlaid) -> None:
    with repair_client(session, plaid, []) as c:
        page = c.get("/", headers=HOST).text
    assert "Chase </script>" not in page
    assert 'const INSTITUTION = "Chase \\u003c/script\\u003e";' in page
    assert 'const MODE = "repair";' in page


def test_repaired_is_404_on_a_normal_link_page(session: Session, plaid: FakePlaid) -> None:
    app = create_app(
        plaid,  # type: ignore[arg-type]
        make_session_factory(session.get_bind()),  # type: ignore[arg-type]
        PlaidEnv.SANDBOX,
        port=PORT,
        session_token=SESSION,
    )
    with TestClient(app, base_url=f"http://127.0.0.1:{PORT}") as c:
        assert c.post("/link/repaired", headers=AUTH).status_code == 404
        assert 'const MODE = "link";' in c.get("/", headers=HOST).text


# --- sync.cli relink ------------------------------------------------------------------


class AutoRepairServer:
    """Stands in for uvicorn.Server: 'the owner finishes Plaid Link' when run."""

    def __init__(self, config: Any) -> None:
        self.app = config.app
        self.should_exit = False

    def run(self) -> None:
        with TestClient(self.app, base_url=f"http://127.0.0.1:{PORT}") as c:
            token = self.app.state.session_token
            c.post("/link/repaired", headers={**HOST, "X-Link-Session": token})


class CancelledServer(AutoRepairServer):
    def run(self) -> None:  # the owner pressed Ctrl+C without finishing
        return


@pytest.fixture
def linked(
    session: Session, migrated_url: str, plaid: FakePlaid, monkeypatch: pytest.MonkeyPatch
) -> Iterator[int]:
    monkeypatch.setenv("DATABASE_URL", migrated_url)
    monkeypatch.setenv("PLAID_ENV", "sandbox")
    db_session.get_engine.cache_clear()
    item_id = register_linked_item(session, plaid, PlaidEnv.SANDBOX, "public-sandbox-x").item_id  # type: ignore[arg-type]
    item = session.get_one(Item, item_id)
    item.status, item.last_error = "needs_attention", "ITEM_LOGIN_REQUIRED"
    session.commit()
    monkeypatch.setattr(cli, "_client", lambda env: plaid)
    yield item_id
    db_session.get_engine.cache_clear()


def relink(monkeypatch: pytest.MonkeyPatch, server: type, *args: str) -> Any:
    monkeypatch.setattr(cli.uvicorn, "Server", server)
    return CliRunner().invoke(cli.app, ["relink", *args, "--no-open"])


def item_count(session: Session) -> int:
    session.expire_all()
    return session.scalar(select(func.count(Item.id))) or 0


def test_relink_repairs_the_same_item_and_syncs_it(
    linked: int, session: Session, plaid: FakePlaid, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = item_count(session)
    result = relink(monkeypatch, AutoRepairServer, str(linked))
    assert result.exit_code == 0, result.output
    assert "No new plan slot is used" in result.output and "Reconnected Chase" in result.output
    assert item_count(session) == before  # never a new Item
    item = session.get_one(Item, linked)
    assert (item.status, item.last_error) == ("ok", None)
    assert plaid.calls.count("exchange_public_token") == 1  # only the original link


def test_relink_cancelled_changes_nothing(
    linked: int, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = relink(monkeypatch, CancelledServer, str(linked))
    assert result.exit_code == 1 and "Not reconnected" in result.output
    session.expire_all()
    assert session.get_one(Item, linked).status == "needs_attention"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"source": "csv"}, "imported from CSV"),
        ({"status": "revoked"}, "it was revoked"),
        ({"last_error": "ITEM_NOT_FOUND"}, "no longer recognizes"),
    ],
)
def test_relink_refuses_items_it_cannot_repair(
    linked: int,
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
    change: dict[str, str],
    message: str,
) -> None:
    item = session.get_one(Item, linked)
    for k, v in change.items():
        setattr(item, k, v)
    session.commit()
    result = relink(monkeypatch, AutoRepairServer, str(linked))
    assert result.exit_code == 1 and message in result.output


def test_relink_without_a_token_refuses(linked: int, monkeypatch: pytest.MonkeyPatch) -> None:
    secrets.delete_access_token(linked, PlaidEnv.SANDBOX)
    result = relink(monkeypatch, AutoRepairServer, str(linked))
    assert result.exit_code == 1 and "No access token" in result.output


def test_items_lists_what_needs_the_owner(
    linked: int, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = session.get_one(Item, linked)
    item.consent_expires_at = dt.datetime.now(dt.UTC) + dt.timedelta(days=10)
    session.commit()
    result = CliRunner().invoke(cli.app, ["items"])
    assert result.exit_code == 0, result.output
    assert f"sign in again with `sync.cli relink {linked}`" in result.output
    assert "bank consent expires" in result.output
