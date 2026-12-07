"""Detect committed outflows and expected income from the ledger (CLAUDE.md §6.4).

Runs after every sync and refreshes ``obligations`` rows (``source =
recurring_detect``, keyed by ``detect_key``):

- **Bills and rent** paid from a bank account (checking, savings, Venmo,
  PayPal): the same payee 3+ times at a steady rhythm (monthly, every 2 weeks,
  weekly) with similar amounts. Subscriptions charged to a credit card are not
  separate obligations: they're inside that card's payment.
- **Income**: the same payer 3+ times at a steady rhythm (paychecks, a
  monthly transfer from family). Tiny amounts (interest) are ignored.
- **Card payments**: each credit card with 2+ payments; the due day comes from
  when it's usually paid, the amount is what's owed now.

Estimates lean conservative, because "can I afford X" must not be optimistic:
bills use the highest recent amount, income the lowest, a card the full
current balance.

Plaid Liabilities (exact statement balances and due dates) isn't used: it
isn't in the Trial plan. ``plaid_liabilities`` is reserved for it.
"""

from __future__ import annotations

import datetime as dt
import itertools
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from statistics import median

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from db import schedule
from db.models import Account, Item, Obligation, Transaction, TransferLink
from db.obligations_edit import owed_now
from db.queries.obligations import MEMO, payee_key

LOOKBACK_DAYS = 180
MIN_OCCURRENCES = 3
MIN_CARD_PAYMENTS = 2
RECENT = 4  # the rhythm is judged on the last few occurrences
MIN_INCOME_CENTS = 5000  # skip interest and other small change
MONTH_END_SHARE = 0.6
CARD_PAYMENT_PFC = "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"
RENT_PFC = "RENT_AND_UTILITIES_RENT"
# (min days, max days, rule, typical period) between consecutive occurrences.
RHYTHMS: tuple[tuple[int, int, str, int], ...] = (
    (6, 8, "weekly", 7),
    (12, 16, "biweekly", 14),
    (24, 37, "monthly", 30),
)


@dataclass
class DetectReport:
    """What one run changed."""

    added: list[str] = field(default_factory=list)
    updated: int = 0
    stopped: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Detected:
    key: str
    kind: str
    account_id: int
    merchant: str | None
    amount_cents: int
    amount_basis: str
    rule: schedule.Rule
    last_seen: dt.date
    evidence: int
    pay_from_account_id: int | None = None


def month_day(dates: list[dt.date]) -> int:
    """Typical day of the month (-1 = last day) from when something happened."""
    recent = dates[-RECENT:]
    month_ends = sum(1 for d in recent if (d + dt.timedelta(days=1)).month != d.month)
    if month_ends / len(recent) >= MONTH_END_SHARE:
        return -1
    counts = Counter(d.day for d in recent)
    best = max(counts.values())
    return next(d.day for d in reversed(recent) if counts[d.day] == best)


def rhythm(dates: list[dt.date]) -> tuple[schedule.Rule, int] | None:
    """(rule, typical period in days) if the recent dates are evenly spaced."""
    recent = dates[-RECENT:]
    gaps = [(b - a).days for a, b in itertools.pairwise(recent)]
    if not gaps:
        return None
    for low, high, name, period in RHYTHMS:
        if all(low <= g <= high for g in gaps):
            if name == "monthly":
                return schedule.monthly(month_day(recent)), period
            return schedule.weekly(2 if name == "biweekly" else 1), period
    return None


def _still_active(last: dt.date, period: int, today: dt.date) -> bool:
    return (today - last).days <= period * 1.5 + 7


def _recurring(session: Session, today: dt.date) -> list[Detected]:
    since = today - dt.timedelta(days=LOOKBACK_DAYS)
    rows = session.execute(
        select(Transaction)
        .join(Account, Account.id == Transaction.account_id)
        .join(Item, Item.id == Account.item_id)
        .where(
            Item.status != "revoked",
            Account.type == "depository",
            Transaction.removed_at.is_(None),
            Transaction.pending.is_(False),
            Transaction.date >= since,
            Transaction.date <= today,
            or_(
                (Transaction.kind == "spend") & (Transaction.amount_cents > 0),
                (Transaction.kind == "income") & (Transaction.amount_cents < 0),
            ),
        )
        .order_by(Transaction.date, Transaction.id)
    ).scalars()
    groups: dict[tuple[int, str, str], list[Transaction]] = defaultdict(list)
    for t in rows:
        key = payee_key(t.merchant_name, t.raw_name)
        if key and t.kind:
            groups[(t.account_id, t.kind, key)].append(t)

    found = []
    for (account_id, kind, key), txns in groups.items():
        typical = median(abs(t.amount_cents) for t in txns)
        steady = [t for t in txns if 0.5 * typical <= abs(t.amount_cents) <= 1.5 * typical]
        if len(steady) < MIN_OCCURRENCES:
            continue
        found_rhythm = rhythm([t.date for t in steady])
        if found_rhythm is None:
            continue
        rule, period = found_rhythm
        last = steady[-1].date
        if not _still_active(last, period, today):
            continue
        recent = [abs(t.amount_cents) for t in steady[-3:]]
        if kind == "income":
            if typical < MIN_INCOME_CENTS:
                continue
            amount, basis, ob_kind = -min(recent), "lowest_recent", "income"
        else:
            amount, basis = max(recent), "highest_recent"
            if any(t.plaid_pfc_detailed == RENT_PFC or t.bucket == "Rent" for t in steady):
                ob_kind = "rent"
            elif any(t.bucket == "Tuition" for t in steady):
                ob_kind = "tuition"
            else:
                ob_kind = "bill"
        found.append(
            Detected(
                key=f"{ob_kind if ob_kind == 'income' else 'out'}:{account_id}:{key}"[:160],
                kind=ob_kind,
                account_id=account_id,
                merchant=MEMO.sub("", steady[-1].merchant_name or steady[-1].raw_name or "")[:120],
                amount_cents=amount,
                amount_basis=basis,
                rule=rule,
                last_seen=last,
                evidence=len(steady),
            )
        )
    return found


def _cards(session: Session, today: dt.date) -> list[Detected]:
    since = today - dt.timedelta(days=LOOKBACK_DAYS)
    cards = session.scalars(
        select(Account)
        .join(Item, Item.id == Account.item_id)
        .where(Item.status != "revoked", Account.type == "credit")
        .order_by(Account.id)
    ).all()
    found = []
    for card in cards:
        payments = session.scalars(
            select(Transaction)
            .where(
                Transaction.account_id == card.id,
                Transaction.removed_at.is_(None),
                Transaction.pending.is_(False),
                Transaction.amount_cents < 0,
                Transaction.date >= since,
                Transaction.date <= today,
                or_(
                    Transaction.kind == "transfer",
                    Transaction.plaid_pfc_detailed == CARD_PAYMENT_PFC,
                ),
            )
            .order_by(Transaction.date)
        ).all()
        if len(payments) < MIN_CARD_PAYMENTS:
            continue
        payers = session.execute(
            select(Transaction.account_id)
            .join(TransferLink, TransferLink.out_txn_id == Transaction.id)
            .where(TransferLink.in_txn_id.in_([p.id for p in payments]))
        ).scalars()
        pay_from = Counter(payers).most_common(1)
        found.append(
            Detected(
                key=f"card:{card.id}",
                kind="card_statement",
                account_id=card.id,
                merchant=None,
                amount_cents=owed_now(session, card.id),
                amount_basis="current_balance",
                rule=schedule.monthly(month_day([p.date for p in payments])),
                last_seen=payments[-1].date,
                evidence=len(payments),
                pay_from_account_id=pay_from[0][0] if pay_from else None,
            )
        )
    return found


def detect_obligations(session: Session, today: dt.date, now: dt.datetime) -> DetectReport:
    """Refresh detected obligations; never undo the owner's changes. Caller commits."""
    report = DetectReport()
    existing = {
        o.detect_key: o
        for o in session.scalars(select(Obligation).where(Obligation.detect_key.is_not(None)))
    }
    seen: set[str] = set()
    for d in _recurring(session, today) + _cards(session, today):
        seen.add(d.key)
        row = existing.get(d.key)
        if row is None:
            row = Obligation(
                kind=d.kind,
                source="recurring_detect",
                detect_key=d.key,
                status="active",
                amount_basis=d.amount_basis,
                amount_cents=d.amount_cents,
                rrule=str(d.rule),
            )
            session.add(row)
            report.added.append(d.key)
        else:
            report.updated += 1
            if row.status == "stopped":
                row.status = "active"
        row.account_id = d.account_id
        row.merchant = d.merchant
        row.last_seen = d.last_seen
        row.evidence_count = d.evidence
        row.last_detected_at = now
        if row.pay_from_account_id is None:
            row.pay_from_account_id = d.pay_from_account_id
        if row.amount_basis != "owner":
            row.amount_basis = d.amount_basis
            row.amount_cents = d.amount_cents
        if not row.schedule_by_owner:
            row.rrule = str(d.rule)
            row.due_date = None

    for key, row in existing.items():
        if key is None or key in seen:
            continue
        if row.kind == "card_statement" and row.amount_basis == "current_balance":
            assert row.account_id is not None  # noqa: S101 (card rows always have one)
            row.amount_cents = owed_now(session, row.account_id)  # owner-scheduled cards
        if (
            row.source == "recurring_detect"
            and row.status == "active"
            and not row.schedule_by_owner
        ):
            row.status = "stopped"
            report.stopped.append(key)
    session.flush()
    return report
