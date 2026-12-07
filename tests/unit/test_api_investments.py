"""Investments endpoint (CLAUDE.md §13.4, chunk 26): same numbers as get_holdings."""

from __future__ import annotations

import datetime as dt

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from db.models import InvestmentTxn
from db.session import make_engine, make_session_factory
from evals.fixture import NOW, build_fixture_db
from mcp_server.tools import holdings as tools
from mcp_server.tools._common import ToolEnv, usd
from tests import factories as f

IDENTIFIERS = f.PLAID_ID


@pytest.fixture(scope="module")
def env(tmp_path_factory: pytest.TempPathFactory) -> ToolEnv:
    url = build_fixture_db(tmp_path_factory.mktemp("inv") / "evals.db")
    return ToolEnv(make_session_factory(make_engine(url, read_only=True)), now=lambda: NOW)


@pytest.fixture(scope="module")
def client(env: ToolEnv) -> TestClient:
    return TestClient(create_app(env.session_factory, env.now), base_url="http://localhost")


def test_matches_get_holdings(client: TestClient, env: ToolEnv) -> None:
    r = client.get("/api/investments")
    api, tool = r.json(), tools.get_holdings(env, limit=500)
    assert usd(api["total_value_cents"]) == tool["total_value_usd"]
    assert usd(api["cost_basis_cents"]) == tool["cost_basis_usd"]
    assert usd(api["gain_cents"]) == tool["unrealized_gain_usd"]
    assert api["gain_pct"] == tool["unrealized_gain_pct"]
    assert usd(api["value_without_cost_basis_cents"]) == tool["value_without_cost_basis_usd"]
    assert [(a["type"], usd(a["value_cents"]), a["pct"]) for a in api["allocation"]] == [
        (a["type"], a["value_usd"], a["pct"]) for a in tool["allocation"]
    ]
    assert [
        (p["ticker"], usd(p["value_cents"]), p["pct"], p["gain_pct"]) for p in api["positions"]
    ] == [
        (p["ticker"], p["value_usd"], p["pct_of_portfolio"], p["gain_pct"])
        for p in tool["positions"]
    ]
    act, tact = api["activity"], tool["activity_last_12_months"]
    assert usd(act["money_added_cents"]) == tact["money_added_usd"]
    assert usd(act["dividends_interest_cents"]) == tact["dividends_and_interest_usd"]
    assert usd(act["bought_cents"]) == tact["bought_usd"]
    assert act["transactions"] == tact["transactions"]
    assert api["accounts"] and all(a["balance_cents"] is not None for a in api["accounts"])
    assert not IDENTIFIERS.search(r.text)


def test_one_account(client: TestClient) -> None:
    every = client.get("/api/investments").json()
    acct = every["accounts"][0]["account_id"]
    one = client.get("/api/investments", params={"account_id": acct}).json()
    assert {p["account_id"] for p in one["positions"]} <= {acct}
    assert [a["account_id"] for a in one["accounts"]] == [acct]


def test_no_positions_still_shows_accounts_and_activity(migrated_url: str) -> None:
    """Plaid sometimes sends activity and balances but no positions (Fidelity, Dec 2026)."""
    rw = make_session_factory(make_engine(migrated_url))
    with rw() as s:
        acct = f.account(s, type="investment", name="Individual", mask="9001")
        f.snapshot(s, acct, "2026-11-19", 250_000)
        s.add(
            InvestmentTxn(
                account_id=acct.id,
                plaid_investment_transaction_id="inv_1",
                date=dt.date(2026, 11, 3),
                type="cash",
                subtype="deposit",
                amount_cents=-50_000,
            )
        )
        s.commit()
    factory = make_session_factory(make_engine(migrated_url, read_only=True))
    body = TestClient(create_app(factory, lambda: NOW), base_url="http://localhost").get(
        "/api/investments"
    )
    data = body.json()
    assert data["positions"] == [] and data["total_value_cents"] == 0
    assert [a["balance_cents"] for a in data["accounts"]] == [250_000]
    assert data["activity"]["money_added_cents"] == 50_000
    assert data["activity"]["transactions"] == 1
    assert not IDENTIFIERS.search(body.text)


def test_empty_database(migrated_url: str) -> None:
    factory = make_session_factory(make_engine(migrated_url, read_only=True))
    data = (
        TestClient(create_app(factory, lambda: NOW), base_url="http://localhost")
        .get("/api/investments")
        .json()
    )
    assert data["accounts"] == [] and data["positions"] == [] and data["gain_pct"] is None
