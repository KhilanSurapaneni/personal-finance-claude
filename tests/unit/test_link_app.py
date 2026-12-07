from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from common.config import PlaidEnv
from db.session import make_session_factory
from sync.link_app import create_app
from sync.plaid_client import PlaidError
from tests.fakes import TOKEN, FakePlaid

PORT = 8611
SESSION = "test-session-token"
HOST = {"host": f"127.0.0.1:{PORT}"}
AUTH = {**HOST, "X-Link-Session": SESSION}


@pytest.fixture
def plaid() -> FakePlaid:
    return FakePlaid()


@pytest.fixture
def client(engine: Engine, plaid: FakePlaid) -> Iterator[TestClient]:
    app = create_app(
        plaid,  # type: ignore[arg-type]
        make_session_factory(engine),
        PlaidEnv.SANDBOX,
        port=PORT,
        session_token=SESSION,
    )
    with TestClient(app, base_url=f"http://127.0.0.1:{PORT}") as c:
        yield c


def exchange_body(**over: object) -> dict[str, object]:
    body: dict[str, object] = {
        "public_token": "public-sandbox-abcdef",
        "institution_id": "ins_3",
        "institution_name": "Chase",
        "accounts": [{"mask": "1111"}, {"mask": "2222"}],
    }
    body.update(over)
    return body


def test_page_embeds_session_and_security_headers(client: TestClient) -> None:
    r = client.get("/", headers=HOST)
    assert r.status_code == 200
    assert SESSION in r.text and "cdn.plaid.com/link/v2/stable/link-initialize.js" in r.text
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("host", ["evil.example.com", "127.0.0.1:9999", "192.168.1.5:8611"])
def test_foreign_host_rejected(client: TestClient, host: str) -> None:
    r = client.get("/", headers={"host": host})
    assert r.status_code == 400


@pytest.mark.parametrize("path", ["/link/token", "/link/exchange"])
@pytest.mark.parametrize("headers", [HOST, {**HOST, "X-Link-Session": "wrong"}])
def test_api_requires_session_token(
    client: TestClient, plaid: FakePlaid, path: str, headers: dict[str, str]
) -> None:
    r = client.post(path, json=exchange_body(), headers=headers)
    assert r.status_code == 403
    assert plaid.calls == []


def test_link_token(client: TestClient) -> None:
    r = client.post("/link/token", json={}, headers=AUTH)
    assert r.json() == {"link_token": "link-sandbox-token"}


def test_exchange_then_items_listing(client: TestClient) -> None:
    r = client.post("/link/exchange", json=exchange_body(), headers=AUTH)
    assert r.status_code == 200, r.text
    assert r.json() == {"item_id": 1, "institution": "Chase", "accounts": 2, "more_allowed": True}
    assert TOKEN not in r.text
    items = client.get("/items", headers=AUTH).json()
    assert items == [{"item_id": 1, "institution": "Chase", "status": "ok", "accounts": 2}]


def test_duplicate_returns_409(client: TestClient) -> None:
    assert client.post("/link/exchange", json=exchange_body(), headers=AUTH).status_code == 200
    r = client.post("/link/exchange", json=exchange_body(), headers=AUTH)
    assert r.status_code == 409
    assert "update mode" in r.json()["detail"]


def test_plaid_error_returns_code_only(engine: Engine) -> None:
    plaid = FakePlaid(exchange_error=PlaidError("INVALID_INPUT", "INVALID_PUBLIC_TOKEN", "req9"))
    app = create_app(
        plaid,
        make_session_factory(engine),
        PlaidEnv.SANDBOX,  # type: ignore[arg-type]
        port=PORT,
        session_token=SESSION,
    )
    with TestClient(app, base_url=f"http://127.0.0.1:{PORT}") as c:
        r = c.post("/link/exchange", json=exchange_body(), headers=AUTH)
    assert r.status_code == 502
    assert r.json() == {"detail": "INVALID_PUBLIC_TOKEN"}


def test_exchange_validates_body(client: TestClient) -> None:
    r = client.post("/link/exchange", json=exchange_body(public_token="x"), headers=AUTH)
    assert r.status_code == 422


def test_random_session_token_when_not_given(engine: Engine) -> None:
    a = create_app(FakePlaid(), make_session_factory(engine), PlaidEnv.SANDBOX, port=PORT)  # type: ignore[arg-type]
    b = create_app(FakePlaid(), make_session_factory(engine), PlaidEnv.SANDBOX, port=PORT)  # type: ignore[arg-type]
    assert a.state.session_token != b.state.session_token
    assert len(a.state.session_token) >= 32


def test_production_session_links_only_once(engine: Engine, plaid: FakePlaid) -> None:
    app = create_app(
        plaid,  # type: ignore[arg-type]
        make_session_factory(engine),
        PlaidEnv.PRODUCTION,
        port=PORT,
        session_token=SESSION,
        item_cap=10,
        max_links=1,
    )
    with TestClient(app, base_url=f"http://127.0.0.1:{PORT}") as c:
        first = c.post("/link/exchange", json=exchange_body(), headers=AUTH)
        assert first.status_code == 200 and first.json()["more_allowed"] is False
        second = c.post(
            "/link/exchange",
            json=exchange_body(institution_id="ins_4", institution_name="Discover"),
            headers=AUTH,
        )
    assert second.status_code == 409 and "again" in second.json()["detail"]
    assert plaid.calls.count("exchange_public_token") == 1
