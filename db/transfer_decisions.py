"""Owner decisions about transfers (Phase 5, chunk 34), shared by the CLI, Claude and the dashboard.

The matcher (``sync.rules.apply_transfers``) re-runs over the whole ledger after
every sync. These decisions are rows it reads and never overrides:

- **confirm**: an automatic link becomes ``decided_by`` (kept as is, even if
  the rule would no longer make it);
- **not a transfer**: each transaction gets a ``transfer_exclusions`` row and is
  never paired again, so it counts as spending or income;
- **pair**: the owner links two sides themselves (``rule = 'manual'``);
- **undo**: removes the decisions on a transaction, so the rules decide again.

Nothing here edits ``transactions``; the kinds follow when the rules re-run.
The CLI runs them right away; Claude and the dashboard can't, so they add a
``rules_requests`` row and the ``sync`` daemon re-runs the rules within a minute.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from db.models import (
    DECIDERS,
    Account,
    RulesRequest,
    Transaction,
    TransferExclusion,
    TransferLink,
)

MANUAL_RULE = "manual"
PAIR_WINDOW_DAYS = 10  # a manual pair can be further apart than the rules' window, not much


class DecisionError(ValueError):
    """A decision that can't be made; the message is safe to show the owner."""


@dataclass
class Decision:
    """What a decision changed, for replies."""

    action: str
    txn_ids: list[int] = field(default_factory=list)
    link_id: int | None = None
    removed: int = 0


def _by(by: str) -> str:
    if by not in DECIDERS:
        raise DecisionError(f"unknown decider {by!r}")
    return by


@dataclass(frozen=True)
class _Txn:
    """Only what a decision needs: Claude's writer can't read names or memos."""

    id: int
    account_id: int
    amount_cents: int
    date: dt.date


def _txn(session: Session, txn_id: int) -> _Txn:
    row = session.execute(
        select(
            Transaction.id, Transaction.account_id, Transaction.amount_cents, Transaction.date
        ).where(Transaction.id == txn_id, Transaction.removed_at.is_(None))
    ).one_or_none()
    if row is None:
        raise DecisionError(f"there's no transaction {txn_id}")
    return _Txn(row.id, row.account_id, row.amount_cents, row.date)


def owner_decided(link: TransferLink) -> bool:
    """A link the owner decided themselves (manual pairs from before decided_by included)."""
    return link.decided_by == "owner" or (link.rule == MANUAL_RULE and link.decided_by is None)


OWNER_ONLY = (
    "the owner decided this one themselves; they can change it with "
    "`sync.cli transfers` or in the dashboard"
)


def _may_change(who: str, *, link: TransferLink | None = None, by: str | None = None) -> None:
    """Claude never undoes the owner's own decisions."""
    if who == "claude" and ((link is not None and owner_decided(link)) or by == "owner"):
        raise DecisionError(OWNER_ONLY)


def _link_with(session: Session, txn_id: int) -> TransferLink | None:
    return session.scalar(
        select(TransferLink).where(
            or_(TransferLink.out_txn_id == txn_id, TransferLink.in_txn_id == txn_id)
        )
    )


def request_rules(session: Session, by: str, now: dt.datetime) -> None:
    """Ask the sync daemon to re-run the ledger rules soon (Claude and the dashboard)."""
    session.add(RulesRequest(requested_by=_by(by), requested_at=now))


def confirm(session: Session, link_id: int, by: str, now: dt.datetime) -> Decision:
    """Keep a link the matcher made, as the owner's decision. Caller commits."""
    link = session.get(TransferLink, link_id)
    if link is None:
        raise DecisionError(f"there's no transfer link {link_id}")
    if link.decided_by is None and link.rule != MANUAL_RULE:
        link.decided_by, link.decided_at, link.confirmed = _by(by), now, True
    ids = [i for i in (link.out_txn_id, link.in_txn_id) if i is not None]
    session.flush()
    return Decision("confirm", ids, link.id)


def not_transfer(session: Session, txn_ids: list[int], by: str, now: dt.datetime) -> Decision:
    """These transactions aren't transfers: never pair them again. Caller commits."""
    if not 1 <= len(set(txn_ids)) <= 2:
        raise DecisionError("give one transaction, or the two sides of a pair")
    who = _by(by)
    removed = 0
    for txn_id in dict.fromkeys(txn_ids):
        _txn(session, txn_id)
        link = _link_with(session, txn_id)
        if link is not None and (link.decided_by is not None or link.rule == MANUAL_RULE):
            _may_change(who, link=link)
            session.delete(link)  # a decided link the decider changed their mind about
            removed += 1
        if session.scalar(select(TransferExclusion).where(TransferExclusion.txn_id == txn_id)):
            continue
        session.add(TransferExclusion(txn_id=txn_id, decided_by=who, decided_at=now))
    session.flush()
    return Decision("not_transfer", list(dict.fromkeys(txn_ids)), removed=removed)


def pair(session: Session, out_id: int, in_id: int, by: str, now: dt.datetime) -> Decision:
    """Link money out of one account with the same money into another. Caller commits."""
    out, in_ = _txn(session, out_id), _txn(session, in_id)
    if out.amount_cents <= 0 or in_.amount_cents >= 0:
        raise DecisionError("the first must be money out and the second money in")
    if out.amount_cents != -in_.amount_cents:
        raise DecisionError("the two sides must be the same amount")
    if out.account_id == in_.account_id:
        raise DecisionError("the two sides must be in different accounts")
    if abs((out.date - in_.date).days) > PAIR_WINDOW_DAYS:
        raise DecisionError(f"the two sides are more than {PAIR_WINDOW_DAYS} days apart")
    who = _by(by)
    removed = 0
    for txn in (out, in_):
        link = _link_with(session, txn.id)
        if link is not None:
            if link.decided_by is not None or link.rule == MANUAL_RULE:
                _may_change(who, link=link)
                raise DecisionError(
                    f"transaction {txn.id} is already in a transfer you decided; undo it first"
                )
            session.delete(link)  # an automatic guess; the rules won't remake it (decided)
            removed += 1
        excluded = session.scalar(
            select(TransferExclusion).where(TransferExclusion.txn_id == txn.id)
        )
        if excluded is not None:
            _may_change(who, by=excluded.decided_by)
            session.delete(excluded)
    session.flush()
    link = TransferLink(
        out_txn_id=out.id,
        in_txn_id=in_.id,
        rule=MANUAL_RULE,
        confidence="high",
        confirmed=True,
        decided_by=who,
        decided_at=now,
    )
    session.add(link)
    session.flush()
    return Decision("pair", [out.id, in_.id], link.id, removed)


def undo(session: Session, txn_id: int, by: str = "owner") -> Decision:
    """Remove the decisions on a transaction; the rules decide again. Caller commits.

    Claude (``by='claude'``) can only undo its own decisions.
    """
    who = _by(by)
    _txn(session, txn_id)
    removed = 0
    link = _link_with(session, txn_id)
    excluded = session.scalar(select(TransferExclusion).where(TransferExclusion.txn_id == txn_id))
    if link is not None and (link.decided_by is not None or link.rule == MANUAL_RULE):
        _may_change(who, link=link)
    if excluded is not None:
        _may_change(who, by=excluded.decided_by)
    if link is not None and (link.decided_by is not None or link.rule == MANUAL_RULE):
        if link.rule == MANUAL_RULE:
            session.delete(link)
        else:
            link.decided_by, link.decided_at = None, None
        removed += 1
    if excluded is not None:
        session.delete(excluded)
        removed += 1
    if not removed:
        raise DecisionError(f"transaction {txn_id} has no transfer decision to undo")
    session.flush()
    return Decision("undo", [txn_id], removed=removed)


def account_types(session: Session, txn_ids: list[int]) -> dict[int, str]:
    """Account type per transaction id (the matcher uses it for manual links' kind)."""
    rows = session.execute(
        select(Transaction.id, Account.type)
        .join(Account, Account.id == Transaction.account_id)
        .where(Transaction.id.in_(txn_ids))
    ).all()
    return {r.id: r.type for r in rows}
