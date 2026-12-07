"""Owner edits to obligations, shared by the CLI and Claude (Phase 5, chunk 32).

Every change made here is *owner-marked*, so the detection that runs after
each sync (``sync.obligations.detect_obligations``) never overwrites it:

- an amount the owner sets → ``amount_basis = 'owner'``;
- a schedule the owner sets → ``schedule_by_owner = True``;
- an obligation the owner turns off → ``status = 'off'`` (detection never turns
  it back on).

Claude's connection can only make these changes (``db.session``'s writer
guard checks the same rules in the database), and only when the owner asks in
chat (the MCP tools require their words, which go to the audit log).

Amounts passed in are always positive cents; income is stored negative
(Plaid's sign: positive = money out).
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from db import schedule
from db.models import Account, BalanceSnapshot, Obligation

ADDABLE_KINDS = ("rent", "tuition", "bill", "income")
LABEL_MAX = 60
MAX_CENTS = 10**11  # $1 billion: a typo guard, not a policy


class ObligationError(ValueError):
    """An edit that can't be made; the message is safe to show the owner."""


@dataclass(frozen=True)
class Change:
    """What an edit did, for the CLI's and Claude's replies."""

    obligation: Obligation
    created: bool = False


def clean_label(value: str) -> str:
    """The owner's name for an obligation: one line, printable, at most 60 characters."""
    name = " ".join(value.split())
    if not name:
        raise ObligationError("the name can't be empty")
    if len(name) > LABEL_MAX:
        raise ObligationError(f"the name is longer than {LABEL_MAX} characters")
    if any(not ch.isprintable() for ch in name):
        raise ObligationError("the name has control characters")
    return name


def _amount(cents: int) -> int:
    if not 0 < cents <= MAX_CENTS:
        raise ObligationError("the amount must be more than $0")
    return cents


def rule_from(day: int | None = None, every_weeks: int | None = None) -> schedule.Rule | None:
    """A monthly (``day``, -1 = last day) or every-N-weeks schedule, or None."""
    if day is not None and every_weeks is not None:
        raise ObligationError("give a day of the month or every N weeks, not both")
    try:
        if day is not None:
            return schedule.monthly(day)
        if every_weeks is not None:
            return schedule.weekly(every_weeks)
    except schedule.ScheduleError as exc:
        raise ObligationError(str(exc)) from None
    return None


def owed_now(session: Session, account_id: int) -> int:
    """Latest reported balance owed on a card, in cents (never negative)."""
    current = session.scalar(
        select(BalanceSnapshot.current_cents)
        .where(BalanceSnapshot.account_id == account_id)
        .order_by(BalanceSnapshot.date.desc())
        .limit(1)
    )
    return max(current or 0, 0)


def _account(session: Session, account_id: int | None) -> Account | None:
    if account_id is None:
        return None
    account = session.get(Account, account_id)
    if account is None:
        raise ObligationError(f"there's no account {account_id}")
    return account


def get(session: Session, obligation_id: int) -> Obligation:
    """The obligation, or ``ObligationError`` if there's none with that id."""
    ob = session.get(Obligation, obligation_id)
    if ob is None:
        raise ObligationError(f"there's no obligation {obligation_id}")
    return ob


def add(
    session: Session,
    kind: str,
    label: str,
    amount_cents: int,
    *,
    first: dt.date | None = None,
    rule: schedule.Rule | None = None,
    account_id: int | None = None,
) -> Change:
    """Add rent, tuition, a bill or income the owner told us about. Caller commits."""
    if kind not in ADDABLE_KINDS:
        raise ObligationError("the kind must be rent, tuition, bill or income")
    cents = _amount(amount_cents)
    if first is None and (rule is None or rule.freq == "WEEKLY"):
        raise ObligationError("give the date (or the first date, for every N weeks)")
    _account(session, account_id)
    ob = Obligation(
        kind=kind,
        label=clean_label(label),
        account_id=account_id,
        amount_cents=-cents if kind == "income" else cents,
        amount_basis="owner",
        rrule=str(rule) if rule else None,
        due_date=first,
        source="manual",
        status="active",
        schedule_by_owner=True,
    )
    session.add(ob)
    session.flush()
    return Change(ob, created=True)


def set_card_due(
    session: Session, account_id: int, rule: schedule.Rule, *, pay_from: int | None = None
) -> Change:
    """Say when a credit card is paid. The amount stays the balance owed. Caller commits."""
    card = _account(session, account_id)
    if card is None or card.type != "credit":
        raise ObligationError(f"account {account_id} isn't a credit card")
    if pay_from is not None:
        source = _account(session, pay_from)
        if source is None or source.type != "depository":
            raise ObligationError(f"account {pay_from} isn't a bank account")
    key = f"card:{account_id}"
    ob = session.scalar(select(Obligation).where(Obligation.detect_key == key))
    created = ob is None
    if ob is None:
        ob = Obligation(
            kind="card_statement",
            detect_key=key,
            source="manual",
            status="active",
            account_id=account_id,
            amount_basis="current_balance",
            amount_cents=owed_now(session, account_id),
            rrule=str(rule),
            schedule_by_owner=True,
            pay_from_account_id=pay_from,
        )
        session.add(ob)
    else:
        ob.rrule, ob.due_date, ob.schedule_by_owner = str(rule), None, True
        if ob.status == "stopped":
            ob.status = "active"
        if pay_from is not None:
            ob.pay_from_account_id = pay_from
    session.flush()
    return Change(ob, created=created)


def update(
    session: Session,
    obligation_id: int,
    *,
    amount_cents: int | None = None,
    rule: schedule.Rule | None = None,
    label: str | None = None,
    auto: bool = False,
) -> Change:
    """Correct an amount, schedule or name; or go back to detected values. Caller commits."""
    if auto and (amount_cents is not None or rule is not None):
        raise ObligationError(
            "going back to detected values can't be combined with a new amount or day"
        )
    if not auto and amount_cents is None and rule is None and label is None:
        raise ObligationError("nothing to change: give an amount, a day or a name")
    ob = get(session, obligation_id)
    name = clean_label(label) if label is not None else None
    if auto:
        if ob.source != "recurring_detect" and ob.kind != "card_statement":
            raise ObligationError("only detected ones can go back to detected values")
        ob.schedule_by_owner = False
        ob.amount_basis = {"card_statement": "current_balance", "income": "lowest_recent"}.get(
            ob.kind, "highest_recent"
        )
    if amount_cents is not None:
        cents = _amount(amount_cents)
        ob.amount_cents = -cents if ob.kind == "income" else cents
        ob.amount_basis = "owner"
    if rule is not None:
        ob.rrule, ob.due_date, ob.schedule_by_owner = str(rule), None, True
    if name is not None:
        ob.label = name
    session.flush()
    return Change(ob)


def set_status(session: Session, obligation_id: int, *, on: bool) -> Change:
    """Count an obligation again (``on``) or stop counting it. Caller commits."""
    ob = get(session, obligation_id)
    ob.status = "active" if on else "off"
    session.flush()
    return Change(ob)
