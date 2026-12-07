"""HTTP transport: Cloudflare Access JWT checks and the /mcp guard.

A fake "Cloudflare" RSA key signs tokens; every way a request could be forged,
misdirected or abusive must get a bare rejection.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient

from evals.fixture import NOW, build_fixture_db
from evals.run_evals import _env
from mcp_server import __main__ as entry
from mcp_server.auth import AccessConfig, AccessVerifier, AuthError
from mcp_server.http_app import FAILED_AUTH_PER_MIN, MAX_BODY_BYTES, build_http_app
from mcp_server.server import build_server

ISSUER = "https://owner-team.cloudflareaccess.com"
AUD = "aud-tag-for-finance-app"
EMAIL = "owner@example.com"
HOST = "finance.example.com"
KID = "kid-1"

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)

EXPECTED_TOOLS = {
    "get_overview",
    "get_accounts",
    "search_transactions",
    "cash_flow",
    "spending_by_category",
    "recurring_charges",
    "net_worth_history",
    "get_profile",
    "upcoming_obligations",
    "transfer_review_queue",
    "forecast_cash",
    "get_holdings",
}


def jwks(key: rsa.RSAPrivateKey = KEY, kid: str = KID) -> dict[str, Any]:
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    return {"keys": [{**jwk, "kid": kid, "alg": "RS256", "use": "sig"}]}


def token(key: Any = KEY, kid: str = KID, alg: str = "RS256", **claims: Any) -> str:
    now = int(time.time())
    body = {"iss": ISSUER, "aud": [AUD], "email": EMAIL, "iat": now, "exp": now + 300}
    body.update(claims)
    return jwt.encode(
        {k: v for k, v in body.items() if v is not None}, key, algorithm=alg, headers={"kid": kid}
    )


class FakeKeys:
    """Stands in for Cloudflare's certs endpoint and counts fetches."""

    def __init__(self, *sets: dict[str, Any]) -> None:
        self.sets = list(sets) or [jwks()]
        self.calls = 0

    def __call__(self, issuer: str) -> dict[str, Any]:
        assert issuer == ISSUER
        self.calls += 1
        result = self.sets[min(self.calls, len(self.sets)) - 1]
        if isinstance(result, Exception):
            raise result
        return result


CONFIG = AccessConfig(issuer=ISSUER, audience=AUD, allowed_emails=frozenset({EMAIL}))


def verifier(fetch: Any = None, clock: Any = time.time) -> AccessVerifier:
    return AccessVerifier(CONFIG, fetch or FakeKeys(), clock=clock)


# --- verifier -------------------------------------------------------------------


def test_good_token_returns_email() -> None:
    assert verifier().verify(token(email="Owner@Example.com")) == EMAIL


@pytest.mark.parametrize(
    ("make", "reason"),
    [
        (lambda: None, "missing"),
        (lambda: "not-a-jwt", "malformed"),
        (lambda: token(key=OTHER_KEY), "InvalidSignature"),  # forged with the right kid
        (lambda: token(exp=int(time.time()) - 120), "Expired"),
        (lambda: token(aud=["some-other-app"]), "InvalidAudience"),
        (lambda: token(iss="https://evil.cloudflareaccess.com"), "InvalidIssuer"),
        (lambda: token(email="someone@else.com"), "not allowed"),
        (lambda: token(email=None), "not allowed"),
        (lambda: token(exp=None), "MissingRequiredClaim"),
        (lambda: token(kid="kid-unknown"), "unknown signing key"),
        (lambda: token(key="shared-secret-shared-secret-32by", alg="HS256"), "header"),
    ],
)
def test_bad_tokens_rejected(make: Any, reason: str) -> None:
    with pytest.raises(AuthError, match=reason):
        verifier().verify(make())


def test_keys_cached_and_refetched_on_rotation() -> None:
    fetch = FakeKeys(jwks(), jwks(OTHER_KEY, "kid-2"))
    clock = [1000.0]
    v = verifier(fetch, clock=lambda: clock[0])
    v.verify(token())
    v.verify(token())
    assert fetch.calls == 1  # cached
    clock[0] += 120  # past the refetch throttle
    assert v.verify(token(key=OTHER_KEY, kid="kid-2")) == EMAIL
    assert fetch.calls == 2


def test_unknown_kid_cannot_force_constant_refetching() -> None:
    fetch = FakeKeys()
    v = verifier(fetch, clock=lambda: 1000.0)
    for _ in range(5):
        with pytest.raises(AuthError):
            v.verify(token(kid="nope"))
    assert fetch.calls == 1


def test_key_fetch_failure_fails_closed() -> None:
    v = verifier(FakeKeys(OSError("down")))  # type: ignore[arg-type]
    with pytest.raises(AuthError, match="unknown signing key"):
        v.verify(token())


def test_config_requires_everything() -> None:
    with pytest.raises(ValueError):
        AccessConfig(issuer="http://x", audience=AUD, allowed_emails=frozenset({EMAIL}))
    with pytest.raises(ValueError):
        AccessConfig(issuer=ISSUER, audience=AUD, allowed_emails=frozenset())


# --- the /mcp guard over the real MCP server ------------------------------------


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Any:
    url = build_fixture_db(tmp_path_factory.mktemp("http") / "evals.db")
    return build_server(_env(url, NOW, categories=False))


@pytest.fixture
def client(server: Any) -> Iterator[TestClient]:
    app = build_http_app(server, verifier(), public_host=HOST, rate_per_min=5)
    with TestClient(app, base_url=f"https://{HOST}") as c:  # type: ignore[arg-type]
        yield c


RPC_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}


def rpc(
    client: TestClient, method: str, params: dict[str, Any] | None = None, **headers: str
) -> Any:
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    return client.post("/mcp", json=body, headers={**RPC_HEADERS, **headers})


def auth(tok: str | None = None) -> dict[str, str]:
    return {"cf-access-jwt-assertion": tok or token()}


def test_signed_in_owner_can_list_and_call_tools(client: TestClient) -> None:
    r = rpc(client, "tools/list", **auth())
    assert r.status_code == 200
    names = {t["name"] for t in r.json()["result"]["tools"]}
    assert names == EXPECTED_TOOLS  # same tools as stdio, nothing dev-only
    call = rpc(client, "tools/call", {"name": "get_overview", "arguments": {}}, **auth())
    assert call.json()["result"]["structuredContent"]["balances"]["net_worth_usd"] == 17514.51


@pytest.mark.parametrize(
    "headers",
    [
        {},
        auth("garbage"),
        auth(token(email="intruder@example.com")),
        {"authorization": f"Bearer {token()}"},  # only Cloudflare's header counts
    ],
)
def test_unauthenticated_gets_bare_401(client: TestClient, headers: dict[str, str]) -> None:
    r = rpc(client, "tools/list", **headers)
    assert r.status_code == 401 and r.content == b""


def test_other_paths_404_even_when_signed_in(client: TestClient) -> None:
    for path in ("/", "/health", "/mcp/../admin", "/.well-known/oauth-authorization-server"):
        r = client.get(path, headers=auth())
        assert r.status_code == 404 and r.content == b""


def test_wrong_host_rejected(client: TestClient) -> None:
    r = rpc(client, "tools/list", host="evil.example.com", **auth())
    assert r.status_code == 400


def test_oversized_body_rejected(client: TestClient) -> None:
    r = client.post(
        "/mcp",
        content=b"x" * (MAX_BODY_BYTES + 1),
        headers={**RPC_HEADERS, **auth()},
    )
    assert r.status_code == 413


def test_owner_rate_limit(client: TestClient) -> None:
    codes = [rpc(client, "tools/list", **auth()).status_code for _ in range(6)]
    assert codes == [200] * 5 + [429]


def test_repeated_bad_tokens_get_blocked(client: TestClient) -> None:
    for _ in range(FAILED_AUTH_PER_MIN):
        assert rpc(client, "tools/list", **auth("bad")).status_code == 401
    # Now blocked even with a valid token from the same client, until the window passes.
    assert rpc(client, "tools/list", **auth()).status_code == 429


# --- entry point ------------------------------------------------------------------


def test_http_refuses_without_access_settings(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        entry.main(["--http"])
    err = capsys.readouterr().err
    assert "CF_ACCESS_TEAM_DOMAIN" in err and "MCP_PUBLIC_HOST" in err


def test_http_refuses_dev_sql_tool(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name, value in {
        "CF_ACCESS_TEAM_DOMAIN": "owner-team.cloudflareaccess.com",
        "CF_ACCESS_AUD": AUD,
        "MCP_ALLOWED_EMAILS": EMAIL,
        "MCP_PUBLIC_HOST": HOST,
        "DEV_SQL_TOOL": "1",
    }.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit):
        entry.main(["--http"])
    assert "DEV_SQL_TOOL" in capsys.readouterr().err


def test_settings_normalize_issuer_and_emails(monkeypatch: pytest.MonkeyPatch) -> None:
    from common.config import Settings

    s = Settings(
        cf_access_team_domain="https://owner-team.cloudflareaccess.com/",
        mcp_allowed_emails=" Owner@Example.com , ",
    )
    assert s.access_issuer == ISSUER
    assert s.allowed_emails == frozenset({EMAIL})


def test_http_binds_localhost_only() -> None:
    assert entry.HTTP_BIND == "127.0.0.1"
