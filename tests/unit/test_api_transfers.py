"""Transfer review endpoint (Phase 5, chunk 38): same queue as Claude's tool."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from db.session import make_dashboard_engine, make_engine, make_session_factory
from evals.fixture import NOW, build_fixture_db
from mcp_server.tools import transfers as tools
from mcp_server.tools._common import ToolEnv, usd


@pytest.fixture(scope="module")
def fixture_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("transfers") / "evals.db"
    build_fixture_db(path)
    return path


def test_review_matches_transfer_review_queue(fixture_db: Path) -> None:
    url = f"sqlite:///{fixture_db}"
    env = ToolEnv(make_session_factory(make_engine(url, read_only=True)), now=lambda: NOW)
    client = TestClient(create_app(env.session_factory, env.now), base_url="http://localhost")
    api = client.get("/api/transfers/review", params={"limit": 100}).json()
    tool = tools.transfer_review_queue(env, limit=100)
    assert api["total"] == tool["total"] and api["counts"] == tool["counts"]
    assert tool["total"] > 0, "fixture should have something to review"
    assert [
        (i["kind"], i["link_id"], i["out"]["txn_id"], usd(abs(i["out"]["amount_cents"])))
        for i in api["items"]
    ] == [
        (i["kind"], i.get("link_id"), i["out"]["txn_id"], i["out"]["amount_usd"])
        for i in tool["items"]
    ]
    assert api["rules_pending"] is False


def test_a_decision_leaves_the_queue_and_waits_for_the_rules(
    fixture_db: Path, tmp_path: Path
) -> None:
    copy = tmp_path / "copy.db"
    shutil.copy(fixture_db, copy)
    url = f"sqlite:///{copy}"
    app = create_app(
        make_session_factory(make_engine(url, read_only=True)),
        lambda: NOW,
        writer=make_session_factory(make_dashboard_engine(url)),
    )
    client = TestClient(app, base_url="http://localhost:8766")
    before = client.get("/api/transfers/review").json()
    item = before["items"][0]
    body = (
        {"action": "confirm", "link_id": item["link_id"]}
        if item["link_id"]
        else {"action": "not_transfer", "txn_ids": [item["out"]["txn_id"], item["in"]["txn_id"]]}
    )
    r = client.post(
        "/api/transfers/decide",
        json=body,
        headers={"Origin": "http://localhost:8766", "X-Finance-Action": "1"},
    )
    assert r.status_code == 200, r.text
    after = client.get("/api/transfers/review").json()
    assert after["total"] == before["total"] - 1
    assert after["rules_pending"] is True
    assert client.get("/api/health").json()["to_review"]["transfers"] == after["total"]
