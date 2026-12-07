"""Run all ledger rules in the right order (one entry point for sync and the CLI).

1. Load owner category rules.
2. Transfer matching (pairs between the owner's own accounts only).
3. Categorize everything the transfer step didn't claim.

Both steps recompute over the whole ledger, so running this twice is a no-op.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from common.config import get_settings
from db.models import RulesRequest
from sync.rules.apply_transfers import TransferSummary, apply_transfer_rules
from sync.rules.categories import (
    CategorySummary,
    apply_categories,
    load_rules,
)


@dataclass
class LedgerSummary:
    """Outcome of one full rules run."""

    transfers: TransferSummary
    categories: CategorySummary


def apply_ledger_rules(session: Session, *, categories: bool | None = None) -> LedgerSummary:
    """Transfers, then categories. The caller commits.

    ``categories`` defaults to the ``ENABLE_CATEGORIES`` setting. When off, owner
    rules are not loaded and only
    spend / income / refund is derived.
    """
    enabled = get_settings().enable_categories if categories is None else categories
    rules = load_rules(session) if enabled else []
    transfers = apply_transfer_rules(session)
    result = apply_categories(session, rules, enabled=enabled)
    return LedgerSummary(transfers=transfers, categories=result)


def ledger_hook(session: Session, _touched: set[int]) -> None:
    """Post-sync hook for the worker: recompute the whole ledger."""
    apply_ledger_rules(session)


def run_requested(session: Session, now: dt.datetime) -> int:
    """Re-run the rules if Claude or the dashboard asked (a transfer decision).

    Returns how many requests were handled (0 = nothing to do). Calls no Plaid
    API. The caller commits.
    """
    pending = list(session.scalars(select(RulesRequest.id).where(RulesRequest.done_at.is_(None))))
    if not pending:
        return 0
    apply_ledger_rules(session)
    session.execute(update(RulesRequest).where(RulesRequest.id.in_(pending)).values(done_at=now))
    return len(pending)
