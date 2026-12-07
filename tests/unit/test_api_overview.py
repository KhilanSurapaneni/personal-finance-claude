"""Overview endpoints (CLAUDE.md §13.4, chunk 24): same numbers as Claude's tools."""

from __future__ import annotations

import datetime as dt

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from common.config import month_start
from db.session import make_engine, make_session_factory
from evals.fixture import NOW, build_fixture_db
from mcp_server.tools import overview as overview_tools
from mcp_server.tools import spending as spending_tools
from mcp_server.tools._common import ToolEnv, usd
from tests import factories as f


@pytest.fixture(scope="module")
def fixture_url(tmp_path_factory: pytest.TempPathFactory) -> str:
    return build_fixture_db(tmp_path_factory.mktemp("overview") / "evals.db")


@pytest.fixture(scope="module")
def env(fixture_url: str) -> ToolEnv:
    factory = make_session_factory(make_engine(fixture_url, read_only=True))
    return ToolEnv(session_factory=factory, now=lambda: NOW)


@pytest.fixture(scope="module")
def client(env: ToolEnv) -> TestClient:
    return TestClient(create_app(env.session_factory, env.now), base_url="http://localhost")


def test_overview_matches_get_overview(client: TestClient, env: ToolEnv) -> None:
    api = client.get("/api/overview").json()
    tool = overview_tools.get_overview(env)
    b, tb = api["balances"], tool["balances"]
    assert b["date"] == tb["date"]
    assert usd(b["net_worth_cents"]) == tb["net_worth_usd"]
    assert usd(b["cash_cents"]) == tb["cash_usd"]
    assert usd(b["owed_cents"]) == tb["credit_owed_usd"]
    assert usd(b["invested_cents"]) == tb["invested_usd"]
    assert b["accounts_counted"] == tb["accounts_counted"]
    m, tm = api["month_to_date"], tool["month_to_date"]
    assert (m["start"], m["end"]) == (tm["start"], tm["end"])
    assert usd(m["spend_cents"]) == tm["net_spend_usd"]
    assert usd(m["income_cents"]) == tm["income_usd"]
    assert usd(m["net_cents"]) == tm["net_cash_flow_usd"]
    assert usd(m["invested_cents"]) == tm["invested_usd"]
    assert usd(m["possible_reimbursements_cents"]) == tm["possible_reimbursements_usd"]
    assert m["pending_count"] == tm["pending_transactions"]
    assert api["as_of"] == tool["as_of"] and api["data_quality"] == tool["data_quality"]


def test_overview_categories_match_spending_by_category(client: TestClient, env: ToolEnv) -> None:
    m = client.get("/api/overview").json()["month_to_date"]
    tool = spending_tools.spending_by_category(
        env, month_start(NOW.date()).isoformat(), NOW.date().isoformat()
    )
    assert usd(m["categories_total_cents"]) == tool["total_net_spend_usd"]
    assert [
        (c["category"], usd(c["spend_cents"]), c["share_pct"], c["transactions"])
        for c in m["categories"]
    ] == [
        (c["plaid_category"], c["net_spend_usd"], c["share_pct"], c["transactions"])
        for c in tool["categories"]
    ]


def test_net_worth_month_ends_match_net_worth_history(client: TestClient, env: ToolEnv) -> None:
    points = client.get("/api/net-worth", params={"range": "all"}).json()["points"]
    month_ends: dict[str, dict[str, int]] = {}
    for p in points:
        month_ends[p["date"][:7]] = p
    tool = overview_tools.net_worth_history(env, months=60)
    assert tool["series"], "fixture should have snapshot history"
    for s in tool["series"]:
        p = month_ends[s["month"]]
        assert p["date"] == s["as_of_date"]
        assert usd(p["net_worth_cents"]) == s["net_worth_usd"]


def test_net_worth_ranges(client: TestClient) -> None:
    every = client.get("/api/net-worth", params={"range": "all"}).json()
    assert every["since"] is None
    dates = [p["date"] for p in every["points"]]
    assert dates == sorted(dates)
    for r, months in (("3m", 3), ("6m", 6), ("12m", 12)):
        body = client.get("/api/net-worth", params={"range": r}).json()
        since = dt.date.fromisoformat(body["since"])
        assert (NOW.date() - since).days in range(months * 28, months * 31 + 1)
        assert all(p["date"] >= body["since"] for p in body["points"])
        pts = body["points"]
        if len(pts) >= 2:
            assert body["change_cents"] == pts[-1]["net_worth_cents"] - pts[0]["net_worth_cents"]
    latest = every["points"][-1]
    assert latest == client.get("/api/overview").json()["balances"]


def test_net_worth_default_and_bad_range(client: TestClient) -> None:
    assert client.get("/api/net-worth").json()["range"] == "12m"
    assert client.get("/api/net-worth", params={"range": "5y"}).status_code == 422


def test_empty_database(migrated_url: str) -> None:
    factory = make_session_factory(make_engine(migrated_url, read_only=True))
    c = TestClient(create_app(factory, lambda: NOW), base_url="http://localhost")
    body = c.get("/api/overview").json()
    assert body["balances"] is None
    assert body["month_to_date"]["spend_cents"] == 0
    assert body["month_to_date"]["categories"] == []
    nw = c.get("/api/net-worth").json()
    assert nw["points"] == [] and nw["change_cents"] is None


def test_money_is_integer_cents_and_no_identifiers(migrated_url: str) -> None:
    rw = make_session_factory(make_engine(migrated_url))
    with rw() as s:
        acct = f.account(s, name="Checking", mask="1111")
        f.snapshot(s, acct, "2026-11-19", 123_456)
        f.txn(s, acct, 4_250, "2026-11-05", kind="spend", plaid_pfc_primary="FOOD_AND_DRINK")
        s.commit()
    factory = make_session_factory(make_engine(migrated_url, read_only=True))
    c = TestClient(create_app(factory, lambda: NOW), base_url="http://localhost")
    for path in ("/api/overview", "/api/net-worth?range=all"):
        r = c.get(path)
        assert r.headers["cache-control"] == "no-store"
        assert not f.PLAID_ID.search(r.text)
        assert all(isinstance(v, int) for v in _cents_values(r.json()))


def _cents_values(node: object) -> list[object]:
    """Every value whose key ends in ``_cents``, anywhere in a JSON body."""
    if isinstance(node, dict):
        found = [v for k, v in node.items() if k.endswith("_cents") and v is not None]
        return found + [x for v in node.values() for x in _cents_values(v)]
    if isinstance(node, list):
        return [x for v in node for x in _cents_values(v)]
    return []
