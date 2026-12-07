import json
import socket
import threading
import time
from typing import Any

import plaid
import pytest
import urllib3
from plaid.api import plaid_api
from pydantic import SecretStr

from common.config import PlaidEnv
from common.redact import REDACTED, redact
from sync.plaid_client import (
    ALLOWED_PRODUCTS,
    FORBIDDEN_PRODUCTS,
    REQUEST_TIMEOUT,
    ForbiddenProductError,
    PlaidClient,
    PlaidError,
    check_products,
)
from sync.secrets import PlaidCredentials

TOKEN = "access-sandbox-de3ce8ef-33f8-452c-a685-8671031fc0f6"


class FakeApi:
    """Records requests; returns canned responses or raises."""

    def __init__(self, responses: dict[str, Any] | None = None, error: Exception | None = None):
        self.responses = responses or {}
        self.error = error
        self.calls: list[tuple[str, Any]] = []
        self.timeouts: list[Any] = []

    def __getattr__(self, name: str) -> Any:
        def call(request: Any, _request_timeout: Any = None) -> Any:
            self.calls.append((name, request))
            self.timeouts.append(_request_timeout)
            if self.error:
                raise self.error
            return self.responses[name]

        return call


def client(api: FakeApi) -> PlaidClient:
    creds = PlaidCredentials(client_id=SecretStr("cid"), secret=SecretStr("sec"))
    return PlaidClient(PlaidEnv.SANDBOX, creds, api=api)  # type: ignore[arg-type]


# ---------------------------------------------------------------- product guard


def test_allowlist_and_forbidden_lists_do_not_overlap() -> None:
    assert not (ALLOWED_PRODUCTS & FORBIDDEN_PRODUCTS)


@pytest.mark.parametrize("product", [*sorted(FORBIDDEN_PRODUCTS), "balance_plus", "bogus"])
def test_forbidden_products_rejected(product: str) -> None:
    with pytest.raises(ForbiddenProductError):
        check_products(["transactions", product])


def test_money_movement_rejected_before_any_api_call() -> None:
    api = FakeApi()
    with pytest.raises(ForbiddenProductError, match="transfer"):
        client(api).create_link_token("owner", products=["transfer"])
    assert api.calls == []


def test_empty_products_rejected() -> None:
    with pytest.raises(ForbiddenProductError):
        check_products([])


def test_products_normalized() -> None:
    assert check_products([" Transactions "]) == ["transactions"]


# ---------------------------------------------------------------- calls


def test_create_link_token_requests_transactions_with_history() -> None:
    api = FakeApi({"link_token_create": {"link_token": "link-sandbox-abc"}})
    assert client(api).create_link_token("owner") == "link-sandbox-abc"
    ((name, req),) = api.calls
    assert name == "link_token_create"
    assert [str(p) for p in req.products] == ["transactions"]
    assert req.transactions.days_requested == 730
    assert req.user.client_user_id == "owner"


def test_exchange_returns_secret_and_registers_it() -> None:
    api = FakeApi({"item_public_token_exchange": {"access_token": TOKEN, "item_id": "itm_1"}})
    result = client(api).exchange_public_token("public-sandbox-xyz")
    assert result.plaid_item_id == "itm_1"
    assert result.access_token.get_secret_value() == TOKEN
    assert TOKEN not in repr(result)
    assert redact(TOKEN) == REDACTED


def test_sync_passes_cursor_and_parses_page() -> None:
    api = FakeApi(
        {
            "transactions_sync": {
                "added": [{"transaction_id": "t1", "amount": 12.34}],
                "modified": [],
                "removed": [{"transaction_id": "t0"}],
                "accounts": [],
                "next_cursor": "c2",
                "has_more": True,
            }
        }
    )
    page = client(api).sync_transactions(SecretStr(TOKEN), "c1")
    ((_, req),) = api.calls
    assert req.cursor == "c1"
    assert req.access_token == TOKEN
    assert page.added[0]["transaction_id"] == "t1"
    assert page.removed == [{"transaction_id": "t0"}]
    assert (page.next_cursor, page.has_more) == ("c2", True)


def test_first_sync_omits_cursor() -> None:
    api = FakeApi(
        {
            "transactions_sync": {
                "added": [],
                "modified": [],
                "removed": [],
                "next_cursor": "c1",
                "has_more": False,
            }
        }
    )
    client(api).sync_transactions(SecretStr(TOKEN), None)
    ((_, req),) = api.calls
    assert "cursor" not in req.to_dict()


# ---------------------------------------------------------------- errors


def _api_error(body: dict[str, Any]) -> plaid.ApiException:
    exc = plaid.ApiException(status=400, reason="Bad Request")
    exc.body = json.dumps(body)
    return exc


def test_api_errors_reduced_to_codes_without_payload() -> None:
    api = FakeApi(
        error=_api_error(
            {
                "error_type": "ITEM_ERROR",
                "error_code": "ITEM_LOGIN_REQUIRED",
                "request_id": "req123",
                "error_message": f"token {TOKEN} expired",
            }
        )
    )
    with pytest.raises(PlaidError) as info:
        client(api).get_accounts(SecretStr(TOKEN))
    err = info.value
    assert (err.error_type, err.error_code, err.request_id, err.status) == (
        "ITEM_ERROR",
        "ITEM_LOGIN_REQUIRED",
        "req123",
        400,
    )
    assert err.needs_reauth
    assert TOKEN not in str(err)
    assert err.__cause__ is None and err.__suppress_context__


def test_unparseable_error_body() -> None:
    exc = plaid.ApiException(status=500, reason="oops")
    exc.body = "<html>gateway</html>"
    with pytest.raises(PlaidError, match="API_ERROR/UNKNOWN"):
        client(FakeApi(error=exc)).get_item(SecretStr(TOKEN))


def test_real_sdk_client_builds_for_each_env() -> None:
    creds = PlaidCredentials(client_id=SecretStr("cid"), secret=SecretStr("sec"))
    for env in PlaidEnv:
        assert PlaidClient(env, creds).env is env


def test_remove_item_sends_token() -> None:
    api = FakeApi({"item_remove": {"request_id": "r"}})
    client(api).remove_item(SecretStr(TOKEN))
    ((name, request),) = api.calls
    assert name == "item_remove" and request.access_token == TOKEN


def test_never_uses_the_billed_real_time_balance_endpoint() -> None:
    """/accounts/balance/get costs $0.10 a call; cached balances are free."""
    import inspect

    from sync import plaid_client

    source = inspect.getsource(plaid_client)
    assert "accounts_balance_get" not in source and "AccountsBalanceGet" not in source


# ---------------------------------------------------------------- timeouts


def test_every_call_carries_the_request_timeout() -> None:
    api = FakeApi({"accounts_get": {"accounts": []}, "item_get": {"item": {}}})
    c = client(api)
    c.get_accounts(SecretStr(TOKEN))
    c.get_item(SecretStr(TOKEN))
    assert api.timeouts == [REQUEST_TIMEOUT, REQUEST_TIMEOUT]
    connect, read = REQUEST_TIMEOUT
    assert 0 < connect <= 30 and 0 < read <= 300


def test_custom_timeout_is_passed_through() -> None:
    api = FakeApi({"accounts_get": {"accounts": []}})
    creds = PlaidCredentials(client_id=SecretStr("cid"), secret=SecretStr("sec"))
    PlaidClient(PlaidEnv.SANDBOX, creds, api=api, timeout=(1.0, 2.0)).get_accounts(  # type: ignore[arg-type]
        SecretStr(TOKEN)
    )
    assert api.timeouts == [(1.0, 2.0)]


_POOL = urllib3.HTTPConnectionPool("plaid.invalid")


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (
            urllib3.exceptions.ReadTimeoutError(_POOL, "/transactions/sync", "read timed out"),
            "TIMEOUT",
        ),
        (
            urllib3.exceptions.MaxRetryError(
                _POOL, "/item/get", urllib3.exceptions.ConnectTimeoutError("connect timed out")
            ),
            "TIMEOUT",
        ),
        (
            urllib3.exceptions.MaxRetryError(
                _POOL, "/item/get", urllib3.exceptions.ProtocolError("RemoteDisconnected")
            ),
            "CONNECTION",
        ),
        (urllib3.exceptions.ProtocolError("Connection aborted."), "CONNECTION"),
        (ConnectionResetError("reset by peer"), "CONNECTION"),
        (TimeoutError("timed out"), "TIMEOUT"),
    ],
)
def test_network_failures_become_plain_plaid_errors(exc: Exception, code: str) -> None:
    with pytest.raises(PlaidError) as info:
        client(FakeApi(error=exc)).sync_transactions(SecretStr(TOKEN), None)
    err = info.value
    assert (err.error_type, err.error_code) == ("NETWORK_ERROR", code)
    assert not err.needs_reauth and not err.item_gone
    assert err.__cause__ is None and err.__suppress_context__
    assert "plaid.invalid" not in str(err) and TOKEN not in str(err)


def test_a_server_that_never_answers_times_out_instead_of_hanging() -> None:
    """The real SDK against a socket that accepts and then stays silent."""
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        accepted: list[socket.socket] = []
        threading.Thread(target=lambda: accepted.append(server.accept()[0]), daemon=True).start()

        api = plaid_api.PlaidApi(
            plaid.ApiClient(plaid.Configuration(host=f"http://127.0.0.1:{port}"))
        )
        creds = PlaidCredentials(client_id=SecretStr("cid"), secret=SecretStr("sec"))
        c = PlaidClient(PlaidEnv.SANDBOX, creds, api=api, timeout=(2.0, 0.5))
        started = time.monotonic()
        try:
            with pytest.raises(PlaidError) as info:
                c.sync_transactions(SecretStr(TOKEN), None)
        finally:
            for conn in accepted:
                conn.close()
    assert (info.value.error_type, info.value.error_code) == ("NETWORK_ERROR", "TIMEOUT")
    assert time.monotonic() - started < 10
