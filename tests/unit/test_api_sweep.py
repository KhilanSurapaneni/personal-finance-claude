"""Every dashboard endpoint on the eval fixture (CLAUDE.md §13.2, chunk 28).

A new ``/api/*`` route is picked up automatically: it must answer, carry the
same freshness notes as Claude's tools, send money as integer cents and never
include tokens or Plaid IDs. Each endpoint's numbers are compared with its MCP
tool in ``test_api_<screen>.py``.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from api.app import create_app
from db.session import make_engine, make_session_factory
from evals.fixture import NOW, build_fixture_db
from tests import factories as f

COMPARED_WITH_TOOLS = {
    "/api/overview": "test_api_overview",
    "/api/net-worth": "test_api_overview",
    "/api/spending/months": "test_api_spending",
    "/api/transactions": "test_api_spending",
    "/api/recurring": "test_api_spending",
    "/api/investments": "test_api_investments",
    "/api/accounts": "test_api_accounts_profile",
    "/api/profile": "test_api_accounts_profile",
    "/api/forecast": "test_api_plan",
    "/api/upcoming": "test_api_plan",
    "/api/transfers/review": "test_api_transfers",
}
NO_TOOL = {"/api/health", "/api/status"}  # freshness and setup progress, no figures


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> TestClient:
    url = build_fixture_db(tmp_path_factory.mktemp("sweep") / "evals.db")
    app = create_app(make_session_factory(make_engine(url, read_only=True)), lambda: NOW)
    return TestClient(app, base_url="http://localhost")


def _paths(client: TestClient) -> list[str]:
    return sorted(
        r.path
        for r in client.app.routes  # type: ignore[attr-defined]
        if isinstance(r, APIRoute)
        and r.path.startswith("/api/")
        and "{" not in r.path
        and "GET" in r.methods
    )


def test_every_action_is_known(client: TestClient) -> None:
    posts = {
        r.path
        for r in client.app.routes  # type: ignore[attr-defined]
        if isinstance(r, APIRoute) and "POST" in r.methods
    }
    assert posts == {
        "/api/facts/{fact_id}/{action}",
        "/api/transfers/decide",
    }  # see test_api_actions


def _cents(node: Any) -> list[Any]:
    if isinstance(node, dict):
        own = [v for k, v in node.items() if k.endswith("_cents") and v is not None]
        return own + [x for v in node.values() for x in _cents(v)]
    if isinstance(node, list):
        return [x for v in node for x in _cents(v)]
    return []


def test_every_figure_endpoint_is_compared_with_its_tool(client: TestClient) -> None:
    assert set(_paths(client)) == set(COMPARED_WITH_TOOLS) | NO_TOOL


def test_every_endpoint(client: TestClient) -> None:
    for path in _paths(client):
        r = client.get(path)
        assert r.status_code == 200, path
        body = r.json()
        assert "as_of" in body and isinstance(body["data_quality"], list), path
        assert all(isinstance(v, int) for v in _cents(body)), path
        assert not f.PLAID_ID.search(r.text), path
        assert r.headers["cache-control"] == "no-store", path
