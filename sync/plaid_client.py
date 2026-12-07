"""Thin, safe wrapper around the official Plaid SDK.

Safety properties (CLAUDE.md §1 non-goals, §7, §15):
- **Product allowlist.** Only read-only data products can be requested. Anything
  that moves money (Transfer, Payment Initiation, …) or returns full account and
  routing numbers (Auth) raises ``ForbiddenProductError`` before any API call.
- **Tokens stay secret.** Access tokens go in and come out as ``SecretStr``;
  credentials are unwrapped only when building the SDK configuration.
- **Errors carry no payloads.** SDK exceptions are replaced with ``PlaidError``
  holding only Plaid's ``error_type``/``error_code``/``request_id``. The original
  exception (which includes the raw HTTP response) is dropped from the chain.
- **Every call has a timeout.** A dropped connection (e.g. the laptop sleeping
  mid-request) raises ``PlaidError(NETWORK_ERROR, TIMEOUT)`` instead of hanging
  forever and holding the daemon's job lock.
- Only the sync process imports this module.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, TypeVar

import plaid
import urllib3.exceptions
from plaid.api import plaid_api
from plaid.model.accounts_get_request import AccountsGetRequest
from plaid.model.country_code import CountryCode
from plaid.model.investments_holdings_get_request import InvestmentsHoldingsGetRequest
from plaid.model.investments_transactions_get_request import InvestmentsTransactionsGetRequest
from plaid.model.investments_transactions_get_request_options import (
    InvestmentsTransactionsGetRequestOptions,
)
from plaid.model.item_get_request import ItemGetRequest
from plaid.model.item_public_token_exchange_request import ItemPublicTokenExchangeRequest
from plaid.model.item_remove_request import ItemRemoveRequest
from plaid.model.link_token_create_request import LinkTokenCreateRequest
from plaid.model.link_token_create_request_update import LinkTokenCreateRequestUpdate
from plaid.model.link_token_create_request_user import LinkTokenCreateRequestUser
from plaid.model.link_token_transactions import LinkTokenTransactions
from plaid.model.products import Products
from plaid.model.sandbox_item_reset_login_request import SandboxItemResetLoginRequest
from plaid.model.sandbox_public_token_create_request import SandboxPublicTokenCreateRequest
from plaid.model.transactions_sync_request import TransactionsSyncRequest
from plaid.model.transactions_sync_request_options import TransactionsSyncRequestOptions
from pydantic import SecretStr

from common.config import PlaidEnv
from common.redact import register_secret
from sync.secrets import PlaidCredentials

# Read-only data products this app may ever request.
ALLOWED_PRODUCTS: frozenset[str] = frozenset({"transactions", "investments", "liabilities"})

# Explicitly called out so the intent is obvious in code review and tests.
FORBIDDEN_PRODUCTS: frozenset[str] = frozenset(
    {
        "transfer",
        "payment_initiation",
        "standing_orders",
        "pay_by_bank",
        "processor_payments",
        "signal",
        "auth",  # full account + routing numbers; never needed (§7.3)
        "investments_auth",
        "identity",
    }
)

CLIENT_NAME = "Personal Finance"
HISTORY_DAYS = 730  # Plaid serves ~2 years; request all of it on first link
SYNC_PAGE_SIZE = 500
INVESTMENT_PAGE_SIZE = 500
MAX_INVESTMENT_PAGES = 40  # 20,000 transactions: far beyond one person's 2 years
# (connect, read) seconds for every Plaid request. Plaid answers in seconds; the
# read allowance covers large /transactions/sync pages and slow investment pulls.
REQUEST_TIMEOUT: tuple[float, float] = (10.0, 120.0)
NETWORK_ERROR = "NETWORK_ERROR"

_HOSTS: dict[PlaidEnv, str] = {
    PlaidEnv.SANDBOX: plaid.Environment.Sandbox,
    PlaidEnv.PRODUCTION: plaid.Environment.Production,
}

T = TypeVar("T")


class ForbiddenProductError(ValueError):
    """A Plaid product outside the read-only allowlist was requested."""


# Errors the owner fixes by signing in again through Link update mode. Anything
# else (INSTITUTION_DOWN, RATE_LIMIT_EXCEEDED, INTERNAL_SERVER_ERROR, ...) is
# temporary: the Item stays ``ok`` and the next scheduled sync retries.
REAUTH_CODES: frozenset[str] = frozenset(
    {
        "ITEM_LOGIN_REQUIRED",
        "PENDING_EXPIRATION",
        "PENDING_DISCONNECT",
        "INVALID_CREDENTIALS",
        "INSUFFICIENT_CREDENTIALS",
        "INVALID_MFA",
        "ITEM_LOCKED",
        "USER_SETUP_REQUIRED",
        "USER_INPUT_TIMEOUT",
        "NO_ACCOUNTS",
        "ACCESS_NOT_GRANTED",
        "INVALID_UPDATED_USERNAME",
    }
)
# The access token no longer works at all (removed at Plaid or the bank).
GONE_CODES: frozenset[str] = frozenset({"ITEM_NOT_FOUND", "INVALID_ACCESS_TOKEN"})


class PlaidError(RuntimeError):
    """A Plaid API error, reduced to non-sensitive fields."""

    def __init__(
        self,
        error_type: str,
        error_code: str,
        request_id: str | None = None,
        status: int | None = None,
    ) -> None:
        self.error_type = error_type
        self.error_code = error_code
        self.request_id = request_id
        self.status = status
        super().__init__(
            f"Plaid {error_type}/{error_code} (status={status}, request_id={request_id})"
        )

    @property
    def needs_reauth(self) -> bool:
        """True when the owner must repair the Item via Link update mode."""
        return self.error_code in REAUTH_CODES

    @property
    def item_gone(self) -> bool:
        """True when Plaid no longer recognizes the Item: update mode can't fix it."""
        return self.error_code in GONE_CODES


@dataclass(frozen=True)
class ExchangeResult:
    """Result of exchanging a Link public token."""

    plaid_item_id: str
    access_token: SecretStr


@dataclass(frozen=True)
class InvestmentData:
    """Raw dicts from an investments endpoint (mapping happens in ``sync.investments``)."""

    accounts: list[dict[str, Any]] = field(default_factory=list)
    securities: list[dict[str, Any]] = field(default_factory=list)
    holdings: list[dict[str, Any]] = field(default_factory=list)
    transactions: list[dict[str, Any]] = field(default_factory=list)
    request_id: str | None = None  # for Plaid support tickets (not a secret)


@dataclass(frozen=True)
class SyncPage:
    """One page of ``/transactions/sync`` results (raw dicts; mapping happens in the worker)."""

    added: list[dict[str, Any]] = field(default_factory=list)
    modified: list[dict[str, Any]] = field(default_factory=list)
    removed: list[dict[str, Any]] = field(default_factory=list)
    accounts: list[dict[str, Any]] = field(default_factory=list)
    next_cursor: str = ""
    has_more: bool = False
    # NOT_READY / INITIAL_UPDATE_COMPLETE / HISTORICAL_UPDATE_COMPLETE (None if absent)
    update_status: str | None = None


def check_products(products: Iterable[str]) -> list[str]:
    """Validate requested products against the allowlist; return them normalized."""
    normalized = [p.strip().lower() for p in products]
    if not normalized:
        raise ForbiddenProductError("at least one product is required")
    bad = sorted({p for p in normalized if p not in ALLOWED_PRODUCTS})
    if bad:
        raise ForbiddenProductError(
            f"refusing Plaid product(s) {bad}: only {sorted(ALLOWED_PRODUCTS)} are allowed"
        )
    return normalized


def _plaid_error_from(exc: plaid.ApiException) -> PlaidError:
    body: dict[str, Any] = {}
    try:
        body = json.loads(exc.body or "{}")
    except (TypeError, ValueError):
        body = {}
    return PlaidError(
        error_type=str(body.get("error_type") or "API_ERROR"),
        error_code=str(body.get("error_code") or "UNKNOWN"),
        request_id=body.get("request_id"),
        status=getattr(exc, "status", None),
    )


def _network_error_from(exc: BaseException) -> PlaidError:
    timed_out = isinstance(exc, urllib3.exceptions.TimeoutError | TimeoutError) or (
        isinstance(exc, urllib3.exceptions.MaxRetryError)
        and isinstance(exc.reason, urllib3.exceptions.TimeoutError)
    )
    return PlaidError(error_type=NETWORK_ERROR, error_code="TIMEOUT" if timed_out else "CONNECTION")


def _to_dict(obj: Any) -> dict[str, Any]:
    result: dict[str, Any] = obj.to_dict() if hasattr(obj, "to_dict") else dict(obj)
    return result


class PlaidClient:
    """Plaid API calls used by the sync service."""

    def __init__(
        self,
        env: PlaidEnv,
        credentials: PlaidCredentials,
        *,
        api: plaid_api.PlaidApi | None = None,
        timeout: tuple[float, float] = REQUEST_TIMEOUT,
    ) -> None:
        self.env = env
        self._timeout = timeout
        if api is None:
            configuration = plaid.Configuration(
                host=_HOSTS[env],
                api_key={
                    "clientId": credentials.client_id.get_secret_value(),
                    "secret": credentials.secret.get_secret_value(),
                },
            )
            api = plaid_api.PlaidApi(plaid.ApiClient(configuration))
        self._api = api

    def _call(self, fn: Callable[..., T], request: Any) -> T:
        try:
            return fn(request, _request_timeout=self._timeout)
        except plaid.ApiException as exc:
            raise _plaid_error_from(exc) from None
        except (urllib3.exceptions.HTTPError, OSError) as exc:
            # Timeouts, refused or dropped connections, DNS failures. The original
            # exception names the URL and pool; drop it like any other payload.
            raise _network_error_from(exc) from None

    # ------------------------------------------------------------------ Link

    def create_link_token(
        self,
        client_user_id: str,
        products: Iterable[str] = ("transactions",),
        *,
        optional_products: Iterable[str] = (),
        redirect_uri: str | None = None,
    ) -> str:
        """Create a Link token for linking a new Item with read-only products.

        ``optional_products`` are added only where the institution and the
        chosen accounts support them (e.g. Transactions for a Fidelity cash
        account linked for Investments).
        """
        allowed = check_products(products)
        optional = check_products(optional_products) if optional_products else []
        kwargs: dict[str, Any] = {
            "client_name": CLIENT_NAME,
            "language": "en",
            "country_codes": [CountryCode("US")],
            "user": LinkTokenCreateRequestUser(client_user_id=client_user_id),
            "products": [Products(p) for p in allowed],
        }
        if optional:
            kwargs["optional_products"] = [Products(p) for p in optional]
        if "transactions" in allowed or "transactions" in optional:
            kwargs["transactions"] = LinkTokenTransactions(days_requested=HISTORY_DAYS)
        if redirect_uri:
            kwargs["redirect_uri"] = redirect_uri
        response = self._call(self._api.link_token_create, LinkTokenCreateRequest(**kwargs))
        link_token: str = response["link_token"]
        return link_token

    def create_update_link_token(
        self,
        client_user_id: str,
        access_token: SecretStr,
        *,
        account_selection: bool = False,
        redirect_uri: str | None = None,
    ) -> str:
        """Link token in **update mode**: repairs an existing Item, never creates one.

        No products are requested (update mode keeps the Item's). With
        ``account_selection`` the owner can also add or drop accounts.
        """
        kwargs: dict[str, Any] = {
            "client_name": CLIENT_NAME,
            "language": "en",
            "country_codes": [CountryCode("US")],
            "user": LinkTokenCreateRequestUser(client_user_id=client_user_id),
            "access_token": access_token.get_secret_value(),
        }
        if account_selection:
            kwargs["update"] = LinkTokenCreateRequestUpdate(account_selection_enabled=True)
        if redirect_uri:
            kwargs["redirect_uri"] = redirect_uri
        response = self._call(self._api.link_token_create, LinkTokenCreateRequest(**kwargs))
        link_token: str = response["link_token"]
        return link_token

    def exchange_public_token(self, public_token: str) -> ExchangeResult:
        """Exchange a Link public token for a permanent access token.

        The caller must persist the access token to the secret store immediately.
        """
        response = self._call(
            self._api.item_public_token_exchange,
            ItemPublicTokenExchangeRequest(public_token=public_token),
        )
        access_token: str = response["access_token"]
        register_secret(access_token)
        return ExchangeResult(
            plaid_item_id=str(response["item_id"]), access_token=SecretStr(access_token)
        )

    def sandbox_create_public_token(
        self, institution_id: str, products: Iterable[str] = ("transactions",)
    ) -> str:
        """Sandbox only: create a public token without the Link UI (tests, demo seeding)."""
        if self.env is not PlaidEnv.SANDBOX:
            raise RuntimeError("sandbox_create_public_token is only allowed in Sandbox")
        allowed = check_products(products)
        response = self._call(
            self._api.sandbox_public_token_create,
            SandboxPublicTokenCreateRequest(
                institution_id=institution_id, initial_products=[Products(p) for p in allowed]
            ),
        )
        public_token: str = response["public_token"]
        return public_token

    # ------------------------------------------------------------------ data

    def sync_transactions(self, access_token: SecretStr, cursor: str | None) -> SyncPage:
        """Fetch one page of ``/transactions/sync`` starting after ``cursor``."""
        kwargs: dict[str, Any] = {
            "access_token": access_token.get_secret_value(),
            "count": SYNC_PAGE_SIZE,
            "options": TransactionsSyncRequestOptions(
                include_original_description=True,
                include_personal_finance_category=True,
            ),
        }
        if cursor:
            kwargs["cursor"] = cursor
        response = self._call(self._api.transactions_sync, TransactionsSyncRequest(**kwargs))
        return SyncPage(
            added=[_to_dict(t) for t in response["added"]],
            modified=[_to_dict(t) for t in response["modified"]],
            removed=[_to_dict(t) for t in response["removed"]],
            accounts=[_to_dict(a) for a in response.get("accounts", [])],
            next_cursor=str(response["next_cursor"]),
            has_more=bool(response["has_more"]),
            update_status=(
                str(response["transactions_update_status"])
                if response.get("transactions_update_status") is not None
                else None
            ),
        )

    def get_accounts(self, access_token: SecretStr) -> list[dict[str, Any]]:
        """List the Item's accounts with Plaid's cached balances (free).

        Deliberately the only balance source: ``/accounts/balance/get`` asks the
        bank live and is billed per call ($0.10 on Pay-as-you-go, ~$100/month
        at a 4-hourly sync, ~$800/month at the 30-minute one). Cached balances
        are as fresh as the transactions Plaid has, which is what
        reconciliation compares them with.
        """
        response = self._call(
            self._api.accounts_get,
            AccountsGetRequest(access_token=access_token.get_secret_value()),
        )
        return [_to_dict(a) for a in response["accounts"]]

    def get_holdings(self, access_token: SecretStr) -> InvestmentData:
        """Current positions, their securities and the investment accounts."""
        response = self._call(
            self._api.investments_holdings_get,
            InvestmentsHoldingsGetRequest(access_token=access_token.get_secret_value()),
        )
        return InvestmentData(
            accounts=[_to_dict(a) for a in response["accounts"]],
            securities=[_to_dict(x) for x in response["securities"]],
            holdings=[_to_dict(h) for h in response["holdings"]],
            request_id=str(response.get("request_id") or "") or None,
        )

    def get_investment_transactions(
        self, access_token: SecretStr, start: dt.date, end: dt.date
    ) -> InvestmentData:
        """Every investment transaction dated ``start``..``end`` (all pages)."""
        accounts: dict[str, dict[str, Any]] = {}
        securities: dict[str, dict[str, Any]] = {}
        txns: list[dict[str, Any]] = []
        for _ in range(MAX_INVESTMENT_PAGES):
            response = self._call(
                self._api.investments_transactions_get,
                InvestmentsTransactionsGetRequest(
                    access_token=access_token.get_secret_value(),
                    start_date=start,
                    end_date=end,
                    options=InvestmentsTransactionsGetRequestOptions(
                        count=INVESTMENT_PAGE_SIZE, offset=len(txns)
                    ),
                ),
            )
            for a in response["accounts"]:
                accounts[str(a["account_id"])] = _to_dict(a)
            for x in response["securities"]:
                securities[str(x["security_id"])] = _to_dict(x)
            page = [_to_dict(t) for t in response["investment_transactions"]]
            txns.extend(page)
            if not page or len(txns) >= int(response["total_investment_transactions"]):
                break
        return InvestmentData(
            accounts=list(accounts.values()),
            securities=list(securities.values()),
            transactions=txns,
        )

    def remove_item(self, access_token: SecretStr) -> None:
        """Permanently revoke the Item's access token at Plaid (incident use only).

        On the Trial plan this never frees a slot, and the bank must be linked
        again from scratch to get data back.
        """
        self._call(
            self._api.item_remove, ItemRemoveRequest(access_token=access_token.get_secret_value())
        )

    def sandbox_reset_login(self, access_token: SecretStr) -> None:
        """Sandbox only: force ITEM_LOGIN_REQUIRED so update mode can be tried."""
        if self.env is not PlaidEnv.SANDBOX:
            raise ValueError("sandbox_reset_login is for Sandbox Items only")
        self._call(
            self._api.sandbox_item_reset_login,
            SandboxItemResetLoginRequest(access_token=access_token.get_secret_value()),
        )

    def get_item(self, access_token: SecretStr) -> dict[str, Any]:
        """Fetch Item metadata (institution, consented products, error state)."""
        response = self._call(
            self._api.item_get, ItemGetRequest(access_token=access_token.get_secret_value())
        )
        return _to_dict(response["item"])
