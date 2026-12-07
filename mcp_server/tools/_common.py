"""Shared helpers for tool results: money display, freshness envelope, clock."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session, sessionmaker

from common.config import add_months
from db import profile
from db.queries import setup, status

__all__ = ["add_months"]  # re-exported for the tools

if TYPE_CHECKING:
    from mcp_server.audit import AuditSink

Clock = Callable[[], dt.datetime]  # aware "now" in the owner's time zone


@dataclass(frozen=True)
class ToolEnv:
    """What every tool needs: a read-only session factory and the owner's clock."""

    session_factory: sessionmaker[Session]
    now: Clock
    categories: bool = False  # ENABLE_CATEGORIES: expose the app's buckets to Claude
    audit: AuditSink | None = None  # None = don't audit (tests, evals)
    # Claude's only financial write path: propose/reject profile facts (None = no memory).
    profile_writer: sessionmaker[Session] | None = None
    plaid_env: str = "sandbox"  # for the setup steps a fresh install shows
    in_container: bool = False

    @property
    def today(self) -> dt.date:
        return self.now().date()


class ToolInputError(ValueError):
    """Bad arguments from the caller (shown to Claude as a tool error)."""


def usd(cents: int | None) -> float | None:
    """Cents → dollars for display only (the ledger itself stays in integer cents)."""
    return None if cents is None else round(cents / 100, 2)


def envelope(session: Session, env: ToolEnv, payload: dict[str, Any]) -> dict[str, Any]:
    """Attach ``as_of`` and ``data_quality`` to every result (§8.1)."""
    now = env.now()
    fresh = status.as_of(status.item_health(session))
    return {
        "as_of": fresh.astimezone(now.tzinfo).isoformat(timespec="minutes") if fresh else None,
        "currency": "USD",
        **payload,
        "data_quality": status.data_quality(session, now),
    }


NOT_READY_NOTE = (
    "There is no bank data yet, so there are no balances or transactions to report. "
    "Don't answer with zeros: tell the owner where setup stands and the next step "
    "(setup.next_step, with its command)."
)


def setup_gate(env: ToolEnv) -> dict[str, Any] | None:
    """A setup result instead of empty numbers while no account has synced yet, else None."""
    with env.session_factory() as s:
        progress = setup.setup_progress(s, env.plaid_env, in_container=env.in_container)
        if progress.ready:
            return None
        return envelope(s, env, {"setup": progress.as_dict(), "note": NOT_READY_NOTE})


def parse_date(value: str, name: str) -> dt.date:
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        raise ToolInputError(f"{name} must be an ISO date like 2026-08-01") from None


MAX_REQUEST_CHARS = 300


def to_cents(value: float | None, name: str) -> int | None:
    """A dollar amount from Claude as integer cents (never negative), or None."""
    if value is None:
        return None
    try:
        cents = Decimal(str(value)) * 100
    except InvalidOperation:
        raise ToolInputError(f"{name} must be a dollar amount") from None
    if not cents.is_finite():
        raise ToolInputError(f"{name} must be a dollar amount")
    if cents < 0:
        raise ToolInputError(f"{name} can't be negative")
    return int(cents.to_integral_value())


def owner_request_text(value: str) -> str:
    """The owner's own words asking for a change (required for every write; audit-logged)."""
    text = profile.clean_text(value, MAX_REQUEST_CHARS)
    if not text:
        raise ToolInputError(
            "owner_request must quote the owner's own words asking for this change"
        )
    return text


def writer(env: ToolEnv) -> sessionmaker[Session]:
    """Claude's guarded write connection, or an error when the server has none."""
    if env.profile_writer is None:
        raise ToolInputError("changes are not available on this server")
    return env.profile_writer
