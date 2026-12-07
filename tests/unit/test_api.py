"""Dashboard API skeleton (CLAUDE.md §13, Phase 4 chunk 22): read-only, hosts, headers."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
from collections.abc import Iterator
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from api import __main__ as api_main
from api.app import CSP, create_app, page_csp
from common.config import Settings
from db import session as db_session
from db.session import make_engine, make_session_factory
from tests import factories as f

LA = ZoneInfo("America/Los_Angeles")
NOW = dt.datetime(2026, 12, 7, 9, 0, tzinfo=LA)
TAILNET = "my-mac.tail1234.ts.net"


@pytest.fixture
def client(migrated_url: str, tmp_path: Path) -> Iterator[TestClient]:
    factory = make_session_factory(make_engine(migrated_url, read_only=True))
    web = tmp_path / "build"
    (web / "_app" / "immutable").mkdir(parents=True)
    (web / "index.html").write_text("<!doctype html><title>Finance</title>")
    (web / "_app" / "immutable" / "app.123.js").write_text("console.log(1)")
    (tmp_path / "secret.txt").write_text("outside the build folder")
    app = create_app(factory, lambda: NOW, hosts=frozenset({TAILNET}), web_dir=web)
    with TestClient(app, base_url=f"https://{TAILNET}") as c:
        yield c


def test_health(client: TestClient) -> None:
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok" and body["mode"] == "real"
    assert body["as_of"] is None
    assert body["data_quality"] == ["No institutions are linked yet; there is no data."]
    assert body["to_review"] == {"facts": 0, "transfers": 0}
    assert r.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "host", [TAILNET, f"{TAILNET}:443", "localhost:8766", "127.0.0.1:8766", "[::1]:8766"]
)
def test_allowed_hosts(client: TestClient, host: str) -> None:
    assert client.get("/api/health", headers={"host": host}).status_code == 200


@pytest.mark.parametrize("host", ["evil.example.com", "my-mac.attacker.ts.net", "", "10.0.0.5"])
def test_other_hosts_get_a_bare_400(client: TestClient, host: str) -> None:
    r = client.get("/api/health", headers={"host": host})
    assert r.status_code == 400 and r.content == b""
    assert r.headers["content-security-policy"] == CSP  # headers even on rejections


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_read_only_methods(client: TestClient, method: str) -> None:
    r = client.request(method, "/api/health")
    assert r.status_code == 405 and r.headers["allow"] == "GET, HEAD"


def test_security_headers(client: TestClient) -> None:
    h = client.get("/").headers
    assert "default-src 'self'" in h["content-security-policy"]
    assert "frame-ancestors 'none'" in h["content-security-policy"]
    assert h["x-content-type-options"] == "nosniff"
    assert h["referrer-policy"] == "no-referrer"
    assert h["x-frame-options"] == "DENY"


def test_serves_the_built_pwa(client: TestClient) -> None:
    index = client.get("/")
    assert index.status_code == 200 and "<title>Finance</title>" in index.text
    assert index.headers["cache-control"] == "no-cache"
    deep = client.get("/spending/2026-11")  # client-side route
    assert deep.status_code == 200 and "<title>Finance</title>" in deep.text
    asset = client.get("/_app/immutable/app.123.js")
    assert asset.text == "console.log(1)" and "immutable" in asset.headers["cache-control"]
    escape = client.get("/../secret.txt")
    assert "outside the build" not in escape.text
    escape2 = client.get("/%2e%2e/secret.txt")
    assert "outside the build" not in escape2.text


BOOT = "\n\t\t\t{\n\t\t\t\tkit.start();\n\t\t\t}\n\t\t"
BOOT_HASH = "'sha256-" + base64.b64encode(hashlib.sha256(BOOT.encode()).digest()).decode() + "'"


def test_page_csp_allows_only_its_own_inline_script() -> None:
    html = f'<script src="/_app/x.js"></script><div><script>{BOOT}</script></div>'
    csp = page_csp(html)
    assert f"script-src 'self' {BOOT_HASH};" in csp
    assert "unsafe-inline" not in csp.split("script-src", 1)[1].split(";", 1)[0]
    assert page_csp("<p>no scripts</p>") == CSP


def test_spa_fallback_page_gets_its_script_hash(migrated_url: str, tmp_path: Path) -> None:
    (tmp_path / "200.html").write_text(f"<!doctype html><script>{BOOT}</script>")
    factory = make_session_factory(make_engine(migrated_url, read_only=True))
    client = TestClient(
        create_app(factory, lambda: NOW, web_dir=tmp_path), base_url="http://localhost"
    )
    for path in ("/", "/investments", "/200.html"):
        r = client.get(path)
        assert r.status_code == 200 and "kit.start" in r.text
        assert BOOT_HASH in r.headers["content-security-policy"]
    assert BOOT_HASH not in client.get("/api/health").headers["content-security-policy"]


def test_unknown_api_path_is_404_not_the_app(client: TestClient) -> None:
    r = client.get("/api/nope")
    assert r.status_code == 404 and r.json() == {"detail": "not found"}


def test_not_built_yet(migrated_url: str, tmp_path: Path) -> None:
    factory = make_session_factory(make_engine(migrated_url, read_only=True))
    app = create_app(factory, lambda: NOW, web_dir=tmp_path / "missing")
    r = TestClient(app, base_url="http://localhost").get("/")
    assert r.status_code == 404 and "pnpm build" in r.json()["detail"]


def test_demo_mode_flag(migrated_url: str) -> None:
    factory = make_session_factory(make_engine(migrated_url, read_only=True))
    app = create_app(factory, lambda: NOW, demo=True)
    assert TestClient(app, base_url="http://localhost").get("/api/health").json()["mode"] == "demo"


def test_health_freshness_and_no_identifiers(migrated_url: str, client: TestClient) -> None:
    rw = make_session_factory(make_engine(migrated_url))
    with rw() as s:
        acct = f.account(s, name="Checking", mask="1111")
        f.snapshot(s, acct, "2026-12-06", 100_000)
        s.commit()
    body = client.get("/api/health").text
    assert not f.PLAID_ID.search(body)


# --- entry point: settings → app on the read-only engine -------------------------


@pytest.fixture
def settings_db(migrated_url: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[Settings]:
    monkeypatch.setenv("DATABASE_URL", migrated_url)
    monkeypatch.setenv("DASHBOARD_HOSTS", f" {TAILNET.upper()} , other.ts.net")
    db_session.get_engine.cache_clear()
    yield Settings()
    db_session.get_engine.cache_clear()


def test_build_app_is_read_only(settings_db: Settings, tmp_path: Path) -> None:
    assert settings_db.dashboard_host_set == {TAILNET, "other.ts.net"}
    assert api_main.database_problem(settings_db) is None
    app = api_main.build_app(settings_db, web_dir=tmp_path)
    with app.state.session_factory() as s, pytest.raises(OperationalError):
        s.execute(text("INSERT INTO institutions (plaid_institution_id, name) VALUES ('x', 'x')"))
    ok = TestClient(app, base_url=f"https://{TAILNET}").get("/api/health")
    assert ok.status_code == 200


def test_refuses_a_missing_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'nope.db'}")
    settings = Settings()
    problem = api_main.database_problem(settings)
    assert problem is not None and "db upgrade" in problem
    monkeypatch.setattr(api_main, "get_settings", lambda: settings)  # never the real .env
    with pytest.raises(SystemExit):
        api_main.main([])
