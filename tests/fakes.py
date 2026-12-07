"""Fake Plaid client for unit tests (no network)."""

from __future__ import annotations

import datetime as dt
from typing import Any

from pydantic import SecretStr

from sync.plaid_client import ExchangeResult, InvestmentData, PlaidError, SyncPage

TOKEN = "access-sandbox-11111111-2222-3333-4444-555555555555"


class FakePlaid:
    def __init__(
        self,
        *,
        institution_id: str = "ins_3",
        institution_name: str = "Chase",
        accounts: list[dict[str, Any]] | None = None,
        exchange_error: PlaidError | None = None,
        plaid_item_id: str = "item_abc123",
    ) -> None:
        self.institution_id = institution_id
        self.institution_name = institution_name
        self.accounts = (
            accounts
            if accounts is not None
            else [
                {
                    "account_id": "acc_chk",
                    "name": "Checking",
                    "mask": "1111",
                    "type": "depository",
                    "subtype": "checking",
                    "official_name": "TOTAL CHECKING",
                },
                {
                    "account_id": "acc_cc",
                    "name": "Sapphire",
                    "mask": "2222",
                    "type": "credit",
                    "subtype": "credit card",
                },
            ]
        )
        self.exchange_error = exchange_error
        self.plaid_item_id = plaid_item_id
        self.calls: list[str] = []
        # Scripted /transactions/sync responses, consumed in order.
        self.pages: list[SyncPage | PlaidError] = []
        self.cursors_seen: list[str | None] = []
        self.balances: dict[str, dict[str, Any]] = {}
        self.balance_error: PlaidError | None = None
        self.consent_expiration_time: str | None = None
        self.item_error: PlaidError | None = None
        self.update_tokens: list[dict[str, Any]] = []  # update-mode link tokens requested
        self.item_products: list[str] | None = None  # what /item/get reports as added
        # Investments: scripted holdings and investment transactions.
        self.holdings = InvestmentData()
        self.investment_txns = InvestmentData()
        self.investments_error: PlaidError | None = None
        self.investment_ranges: list[tuple[dt.date, dt.date]] = []

    def create_link_token(self, client_user_id: str, *a: Any, **k: Any) -> str:
        self.calls.append("create_link_token")
        return "link-sandbox-token"

    def exchange_public_token(self, public_token: str) -> ExchangeResult:
        self.calls.append("exchange_public_token")
        if self.exchange_error:
            raise self.exchange_error
        return ExchangeResult(plaid_item_id=self.plaid_item_id, access_token=SecretStr(TOKEN))

    def create_update_link_token(
        self, client_user_id: str, access_token: SecretStr, *, account_selection: bool = False
    ) -> str:
        self.calls.append("create_update_link_token")
        self.update_tokens.append(
            {"access_token": access_token.get_secret_value(), "accounts": account_selection}
        )
        return "link-sandbox-update-token"

    def get_item(self, access_token: SecretStr) -> dict[str, Any]:
        self.calls.append("get_item")
        if self.item_error:
            raise self.item_error
        return {
            "institution_id": self.institution_id,
            "institution_name": self.institution_name,
            "consent_expiration_time": self.consent_expiration_time,
            **({"products": self.item_products} if self.item_products is not None else {}),
        }

    def get_accounts(self, access_token: SecretStr) -> list[dict[str, Any]]:
        """Accounts with cached balances (``balance_error`` simulates a failure)."""
        self.calls.append("get_accounts")
        if self.balance_error:
            raise self.balance_error
        out = []
        for acct in self.accounts:
            bal = self.balances.get(acct["account_id"], {"current": 0, "available": None})
            out.append({**acct, "balances": bal})
        return out

    def get_holdings(self, access_token: SecretStr) -> InvestmentData:
        self.calls.append("get_holdings")
        if self.investments_error:
            raise self.investments_error
        return self.holdings

    def get_investment_transactions(
        self, access_token: SecretStr, start: dt.date, end: dt.date
    ) -> InvestmentData:
        self.calls.append("get_investment_transactions")
        if self.investments_error:
            raise self.investments_error
        self.investment_ranges.append((start, end))
        return self.investment_txns

    def sync_transactions(self, access_token: SecretStr, cursor: str | None) -> SyncPage:
        self.calls.append("sync_transactions")
        self.cursors_seen.append(cursor)
        if not self.pages:
            return SyncPage(next_cursor=cursor or "", has_more=False)
        nxt = self.pages.pop(0)
        if isinstance(nxt, PlaidError):
            raise nxt
        return nxt


def ptxn(
    tid: str,
    amount: float,
    date: str = "2026-11-10",
    *,
    account_id: str = "acc_chk",
    merchant: str | None = "Blue Bottle",
    pending: bool = False,
    pending_transaction_id: str | None = None,
    pfc: tuple[str, str] | None = ("FOOD_AND_DRINK", "FOOD_AND_DRINK_COFFEE"),
) -> dict[str, Any]:
    """A Plaid-shaped transaction dict."""
    return {
        "transaction_id": tid,
        "account_id": account_id,
        "amount": amount,
        "iso_currency_code": "USD",
        "date": date,
        "authorized_date": date,
        "merchant_name": merchant,
        "name": (merchant or "UNKNOWN").upper(),
        "original_description": f"POS {(merchant or 'UNKNOWN').upper()} #123",
        "personal_finance_category": {"primary": pfc[0], "detailed": pfc[1]} if pfc else None,
        "payment_channel": "in store",
        "pending": pending,
        "pending_transaction_id": pending_transaction_id,
    }
