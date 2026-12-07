"""Application settings and owner-time-zone helpers.

Settings come from environment variables (optionally a git-ignored ``.env``).
Plaid credentials and access tokens are deliberately NOT settings: they live in
the OS secret store and are loaded only by the ``sync`` process.
"""

from __future__ import annotations

import calendar
import os
from datetime import date, datetime
from enum import StrEnum
from functools import lru_cache
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class AppMode(StrEnum):
    """Which dataset the app runs against."""

    REAL = "real"
    DEMO = "demo"


class PlaidEnv(StrEnum):
    """Plaid API environment."""

    SANDBOX = "sandbox"
    PRODUCTION = "production"


# Where each environment's data lives when DATABASE_URL isn't set. Real
# (production) data and Plaid Sandbox test data never share a file.
DEFAULT_DATABASES = {
    "demo": "sqlite:///demo.db",
    PlaidEnv.SANDBOX.value: "sqlite:///sandbox.db",
    PlaidEnv.PRODUCTION.value: "sqlite:///finance.db",
}
TRIAL_ITEM_CAP = 10


def _db_file(url: str) -> str:
    return url.rsplit("/", 1)[-1].split("?", 1)[0]


class SecretsBackend(StrEnum):
    """Where ``sync`` keeps Plaid keys and access tokens (CLAUDE.md §7.1)."""

    KEYRING = "keyring"  # the OS secret store (macOS Keychain)
    FILE = "file"  # a sops-encrypted (or owner-only plain) JSON file


class Settings(BaseSettings):
    """Process-wide settings loaded from the environment."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", frozen=True)

    app_mode: AppMode = AppMode.REAL
    plaid_env: PlaidEnv = PlaidEnv.SANDBOX
    database_url: str = ""  # filled from DEFAULT_DATABASES when unset
    tz: str = Field(default="America/Los_Angeles")
    # Optional TOML file overriding the bank-specific text patterns the ledger
    # rules use (card issuers, P2P wallets, brokerages). Empty = built-in
    # defaults. See common/ledger_rules.py and ledger_rules.example.toml.
    ledger_rules_file: str = ""
    # Secret store for Plaid keys and access tokens (only `sync` reads it).
    # keyring = the OS store (macOS Keychain); file = SECRETS_FILE, a JSON file
    # encrypted with sops + age (or a plain owner-only file, e.g. a mounted
    # Docker secret). SECRETS_AGE_RECIPIENTS: age public key(s) to encrypt to.
    secrets_backend: SecretsBackend = SecretsBackend.KEYRING
    secrets_file: str = ""
    secrets_age_recipients: str = ""
    dev_sql_tool: bool = False
    # Production Items allowed by the Plaid plan (Trial = 10, and removing an
    # Item never frees a slot). 0 = no cap (Pay-as-you-go).
    plaid_item_cap: int = Field(default=TRIAL_ITEM_CAP, ge=0)
    # Big-bucket categories (Rent, Travel, ...). Off until the owner has looked
    # at real spending and decided which categories they want. While off, every
    # transaction is only spend / income / refund / transfer.
    enable_categories: bool = False

    # Phase 2: the HTTP transport. Cloudflare Access signs the owner in (managed
    # OAuth) and adds a signed JWT to every request it forwards; the MCP server
    # verifies it (mcp_server/auth.py). All four must be set to serve --http.
    cf_access_team_domain: str = ""  # e.g. yourteam.cloudflareaccess.com
    cf_access_aud: str = ""  # the Access application's "Application Audience (AUD) tag"
    mcp_allowed_emails: str = ""  # comma-separated; the owner's sign-in email(s)
    mcp_public_host: str = ""  # tunnel hostname, e.g. finance.example.com
    mcp_rate_limit_per_min: int = Field(default=60, ge=1, le=600)

    # Phase 4: the read-only dashboard (api/), reachable over Tailscale only.
    # Comma-separated hostnames it answers to besides localhost, e.g. the
    # tailnet name `my-mac.tail1234.ts.net` that `tailscale serve` forwards.
    dashboard_hosts: str = ""

    @model_validator(mode="before")
    @classmethod
    def _default_database(cls, data: Any) -> Any:
        """Pick the environment's own database file when DATABASE_URL is unset."""
        if isinstance(data, dict) and not data.get("database_url"):
            mode = str(data.get("app_mode") or AppMode.REAL.value)
            env = str(data.get("plaid_env") or PlaidEnv.SANDBOX.value)
            key = "demo" if mode == AppMode.DEMO.value else env
            data = {**data, "database_url": DEFAULT_DATABASES.get(key, "")}
        return data

    @field_validator("tz")
    @classmethod
    def _valid_tz(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown time zone: {value!r}") from exc
        return value

    @model_validator(mode="after")
    def _secrets_file_set(self) -> Settings:
        if self.secrets_backend is SecretsBackend.FILE and not self.secrets_file.strip():
            raise ValueError("SECRETS_BACKEND=file needs SECRETS_FILE (path to the secrets file)")
        return self

    @model_validator(mode="after")
    def _no_mixed_data(self) -> Settings:
        """Refuse configurations that could mix demo, sandbox and real data (§11, §15)."""
        db_file = _db_file(self.database_url)
        points_at_demo = db_file == "demo.db"
        if self.app_mode is AppMode.REAL and points_at_demo:
            raise ValueError("APP_MODE=real must not use demo.db")
        if self.app_mode is AppMode.DEMO:
            if self.plaid_env is not PlaidEnv.SANDBOX:
                raise ValueError("APP_MODE=demo requires PLAID_ENV=sandbox")
            if not points_at_demo:
                raise ValueError("APP_MODE=demo requires DATABASE_URL pointing at demo.db")
        if self.plaid_env is PlaidEnv.PRODUCTION and db_file in ("sandbox.db", "demo.db"):
            raise ValueError(f"PLAID_ENV=production must not use {db_file} (real data only)")
        if self.plaid_env is PlaidEnv.SANDBOX and db_file == "finance.db":
            raise ValueError(
                "PLAID_ENV=sandbox must not use finance.db (that file is for real data); "
                "use sandbox.db"
            )
        return self

    @property
    def access_issuer(self) -> str:
        """Cloudflare Access issuer URL (``https://<team>.cloudflareaccess.com``)."""
        domain = self.cf_access_team_domain.strip().removeprefix("https://").rstrip("/")
        return f"https://{domain}" if domain else ""

    @property
    def allowed_emails(self) -> frozenset[str]:
        """Lower-cased emails allowed to use the HTTP transport."""
        return frozenset(e.strip().lower() for e in self.mcp_allowed_emails.split(",") if e.strip())

    @property
    def dashboard_host_set(self) -> frozenset[str]:
        """Lower-cased extra hostnames the dashboard accepts (localhost is always allowed)."""
        return frozenset(h.strip().lower() for h in self.dashboard_hosts.split(",") if h.strip())

    def http_settings_missing(self) -> list[str]:
        """Names of the env vars the HTTP transport still needs."""
        required = {
            "CF_ACCESS_TEAM_DOMAIN": self.access_issuer,
            "CF_ACCESS_AUD": self.cf_access_aud.strip(),
            "MCP_ALLOWED_EMAILS": self.allowed_emails,
            "MCP_PUBLIC_HOST": self.mcp_public_host.strip(),
        }
        return [name for name, value in required.items() if not value]

    @property
    def zone(self) -> ZoneInfo:
        """The owner's time zone."""
        return ZoneInfo(self.tz)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the cached process settings."""
    return Settings()


def in_container() -> bool:
    """True inside the project's Docker image (``FINANCE_IN_CONTAINER=1``, set by the image)."""
    return os.environ.get("FINANCE_IN_CONTAINER") == "1"


def now_local(settings: Settings | None = None) -> datetime:
    """Current aware datetime in the owner's time zone."""
    s = settings or get_settings()
    return datetime.now(tz=s.zone)


def today_local(settings: Settings | None = None) -> date:
    """Today's date in the owner's time zone (not UTC)."""
    return now_local(settings).date()


def month_start(day: date) -> date:
    """First day of the month containing ``day``."""
    return day.replace(day=1)


def add_months(day: date, months: int) -> date:
    """Same day ``months`` later (negative = earlier), clamped to the month's end."""
    index = day.year * 12 + day.month - 1 + months
    year, month = divmod(index, 12)
    last = calendar.monthrange(year, month + 1)[1]
    return date(year, month + 1, min(day.day, last))
