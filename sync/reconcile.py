"""Ledger reconciliation (CLAUDE.md §6.5): do the transactions explain the balance?

For each account, over a window between two daily balance snapshots:

    reported change   = balance(end) - balance(start)
    transaction change = sum of posted transactions dated in the window
                         (negated for bank accounts: Plaid's positive = money out;
                          as-is for cards and loans, where the balance is money owed)

If they differ by more than ``TOLERANCE_CENTS`` the ledger is missing (or has an
extra) transaction for that account, and every total that touches it is off.

Timing, learned from real data:

- Banks update balances before transactions arrive (a day or two), so only
  windows ending at least ``SETTLE_DAYS`` ago are judged.
- A snapshot is taken mid-day, so transactions dated on the first or last day
  of the window may land on either side of it. All four ways of counting the
  two boundary days are tried and the closest one is used.
- Pending transactions are left out (Plaid's ``current`` balance excludes them).

Results become ``alerts`` rows (one open alert per account, updated in place and
closed automatically once the numbers agree), together with the ledger
invariants from ``sync.rules.apply_transfers``. ``db.queries.status`` turns
open alerts into ``data_quality`` notes for Claude.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from itertools import product

from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import Account, Alert, BalanceSnapshot, Institution, Item, Transaction
from sync.rules.apply_transfers import check_invariants

SETTLE_DAYS = 2
WINDOW_DAYS = 30
TOLERANCE_CENTS = 100
# Balance moves by this sign times the sum of Plaid amounts.
DIRECTION = {"depository": -1, "credit": 1, "loan": 1}
INVARIANTS_KEY = "invariants"


@dataclass(frozen=True)
class Reconciliation:
    """One account's check."""

    account_id: int
    status: str  # ok | drift | not_enough_history | not_checked
    start: dt.date | None = None
    end: dt.date | None = None
    balance_change_cents: int = 0
    txn_change_cents: int = 0

    @property
    def drift_cents(self) -> int:
        return self.balance_change_cents - self.txn_change_cents


def reconcile_account(
    account_id: int,
    account_type: str,
    snapshots: Iterable[tuple[dt.date, int | None]],
    txns: Iterable[tuple[dt.date, int]],
    today: dt.date,
) -> Reconciliation:
    """Pure check for one account. ``txns`` are posted, non-removed (date, amount_cents)."""
    sign = DIRECTION.get(account_type)
    if sign is None:
        return Reconciliation(account_id, "not_checked")  # e.g. investments: prices move
    cutoff = today - dt.timedelta(days=SETTLE_DAYS)
    usable = sorted((d, c) for d, c in snapshots if c is not None and d <= cutoff)
    if len(usable) < 2:
        return Reconciliation(account_id, "not_enough_history")
    end_day, end_bal = usable[-1]
    earliest = end_day - dt.timedelta(days=WINDOW_DAYS)
    starts = [(d, c) for d, c in usable if earliest <= d < end_day]
    if not starts:
        return Reconciliation(account_id, "not_enough_history")
    start_day, start_bal = starts[0]
    txns = list(txns)

    def txn_change(include_start: bool, include_end: bool) -> int:
        total = sum(
            amt
            for day, amt in txns
            if (start_day < day < end_day)
            or (include_start and day == start_day)
            or (include_end and day == end_day)
        )
        return sign * total

    balance_change = end_bal - start_bal
    # Usual case first (start day already in the opening balance, end day in the closing).
    options = [txn_change(s, e) for s, e in product((False, True), (True, False))]
    best = min(options, key=lambda t: abs(balance_change - t))
    status = "drift" if abs(balance_change - best) > TOLERANCE_CENTS else "ok"
    return Reconciliation(account_id, status, start_day, end_day, balance_change, best)


@dataclass
class ReconcileReport:
    """Everything one run found."""

    results: list[Reconciliation]
    invariant_problems: list[str]
    opened: int = 0
    closed: int = 0


def _open_alert(session: Session, key: str) -> Alert | None:
    return session.scalar(
        select(Alert).where(Alert.key == key, Alert.dismissed_at.is_(None)).order_by(Alert.id)
    )


def _raise(session: Session, key: str, type_: str, payload: dict[str, object]) -> bool:
    """Open or refresh the alert for ``key``. Returns True if it's new."""
    body = json.dumps(payload, sort_keys=True, default=str)
    alert = _open_alert(session, key)
    if alert is None:
        session.add(Alert(type=type_, key=key, payload_json=body))
        return True
    alert.payload_json = body
    return False


def _clear(session: Session, key: str, now: dt.datetime) -> bool:
    alert = _open_alert(session, key)
    if alert is None:
        return False
    alert.dismissed_at = now
    return True


def reconcile_all(session: Session, today: dt.date, now: dt.datetime) -> ReconcileReport:
    """Check every live account plus the ledger invariants; update alerts. Caller commits."""
    accounts = session.execute(
        select(Account, Institution.name)
        .join(Item, Item.id == Account.item_id)
        .join(Institution, Institution.id == Item.institution_id)
        .where(Item.status != "revoked")
        .order_by(Account.id)
    ).all()
    since = today - dt.timedelta(days=WINDOW_DAYS + SETTLE_DAYS + 1)
    report = ReconcileReport(results=[], invariant_problems=check_invariants(session))
    for account, institution in accounts:
        snaps = session.execute(
            select(BalanceSnapshot.date, BalanceSnapshot.current_cents).where(
                BalanceSnapshot.account_id == account.id, BalanceSnapshot.date >= since
            )
        ).all()
        txns = session.execute(
            select(Transaction.date, Transaction.amount_cents).where(
                Transaction.account_id == account.id,
                Transaction.removed_at.is_(None),
                Transaction.pending.is_(False),
                Transaction.date >= since,
            )
        ).all()
        result = reconcile_account(
            account.id,
            account.type,
            [(s.date, s.current_cents) for s in snaps],
            [(t.date, t.amount_cents) for t in txns],
            today,
        )
        report.results.append(result)
        key = f"reconcile:{account.id}"
        if result.status == "drift":
            payload = {
                **asdict(result),
                "drift_cents": result.drift_cents,
                "account": account.display_name or account.name,
                "mask": account.mask,
                "institution": institution,
            }
            report.opened += _raise(session, key, "reconcile_drift", payload)
        elif result.status == "ok":
            report.closed += _clear(session, key, now)
    if report.invariant_problems:
        payload = {
            "count": len(report.invariant_problems),
            "problems": report.invariant_problems[:20],
        }
        report.opened += _raise(session, INVARIANTS_KEY, "ledger_invariant", payload)
    else:
        report.closed += _clear(session, INVARIANTS_KEY, now)
    session.flush()
    return report
