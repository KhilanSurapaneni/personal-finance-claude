"""The transfer review queue (Phase 5, chunk 34), shared by Claude, the dashboard and the CLI.

What the matcher isn't sure of, newest first:

- ``one_sided``: a transfer with no other side in a connected account (a P2P
  cash-out from before a bank's history, a payment to a card with no bank side,
  a one-sided brokerage contribution). Plausible, but the owner should check.
  Bank debits that funded a Venmo/PayPal payment (``p2p_funding``) are left
  out: the payment itself is the spending, so there's nothing to decide.
- ``unconfirmed``: a link the rules marked as a best guess.
- ``possible_pair``: money out of one account and the same amount into another
  within a few days, with no transfer signal, so the rules left them alone.
  Often a coincidence (a refund, a friend paying back), sometimes a transfer.

Links and exclusions the owner already decided never show up here.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from common.text import clean
from db.models import Account, Transaction, TransferExclusion, TransferLink
from db.queries.obligations import AccountRef, account_refs

PAIR_WINDOW_DAYS = 3
PAIR_MIN_CENTS = 2_500  # $25: smaller coincidences aren't worth a look
PAIR_LOOKBACK_DAYS = 120
PAIR_ACCOUNT_TYPES = frozenset({"depository", "credit"})
# One-sided by design and sure: the other side is the Venmo/PayPal payment itself,
# which already counts as spending. Not worth the owner's time.
NOT_REVIEWED = frozenset({"p2p_funding"})
TEXT_MAX = 80

RULE_LABEL = {
    "card_payment": "card payment",
    "card_payment_one_sided": "card payment with no bank side",
    "p2p": "Venmo/PayPal transfer",
    "p2p_funding": "bank or card funding a Venmo/PayPal payment",
    "p2p_cashout_before_history": "Venmo/PayPal cash-out before the bank's history starts",
    "brokerage": "brokerage contribution",
    "internal": "transfer between your accounts at one bank",
    "manual": "paired by you",
}


@dataclass(frozen=True)
class Side:
    """One transaction in a review item (``text`` is third-party: untrusted)."""

    txn_id: int
    date: dt.date
    amount_cents: int
    account: AccountRef | None
    text: str | None


@dataclass(frozen=True)
class ReviewItem:
    """Something for the owner to confirm or reject."""

    kind: str  # one_sided | unconfirmed | possible_pair
    out: Side
    in_: Side | None
    link_id: int | None = None
    rule: str | None = None

    @property
    def date(self) -> dt.date:
        return max(self.out.date, self.in_.date) if self.in_ else self.out.date

    @property
    def explanation(self) -> str:
        if self.kind == "possible_pair":
            return (
                "Same amount out of one account and into another within a few days, "
                "but nothing says it's a transfer, so both count as spending and income."
            )
        what = RULE_LABEL.get(self.rule or "", "transfer")
        if self.kind == "one_sided":
            return f"Counted as a {what}, but the other side isn't in a connected account."
        return f"Counted as a {what}, but the match is a best guess."


@dataclass
class Queue:
    """The review queue, newest first, with how many there are in all."""

    items: list[ReviewItem] = field(default_factory=list)
    total: int = 0
    counts: dict[str, int] = field(default_factory=dict)


def _side(t: Transaction, refs: dict[int, AccountRef]) -> Side:
    text = clean(" ".join(p for p in (t.merchant_name, t.raw_name) if p), TEXT_MAX)
    return Side(t.id, t.date, t.amount_cents, refs.get(t.account_id), text)


def _possible_pairs(
    session: Session, today: dt.date, refs: dict[int, AccountRef], busy: set[int]
) -> list[ReviewItem]:
    since = today - dt.timedelta(days=PAIR_LOOKBACK_DAYS)
    rows = session.scalars(
        select(Transaction).where(
            Transaction.removed_at.is_(None),
            Transaction.pending.is_(False),
            Transaction.date >= since,
            or_(Transaction.kind.is_(None), Transaction.kind.not_in(("transfer", "investment"))),
            or_(
                Transaction.amount_cents >= PAIR_MIN_CENTS,
                Transaction.amount_cents <= -PAIR_MIN_CENTS,
            ),
        )
    ).all()
    types: dict[int, str] = {i: t for i, t in session.execute(select(Account.id, Account.type))}
    by_amount: dict[int, tuple[list[Transaction], list[Transaction]]] = defaultdict(
        lambda: ([], [])
    )
    for t in rows:
        if t.id in busy or types.get(t.account_id) not in PAIR_ACCOUNT_TYPES:
            continue
        outs, ins = by_amount[abs(t.amount_cents)]
        (outs if t.amount_cents > 0 else ins).append(t)
    items: list[ReviewItem] = []
    used: set[int] = set()
    for outs, ins in by_amount.values():
        for o in sorted(outs, key=lambda t: (t.date, t.id)):
            match = next(
                (
                    i
                    for i in sorted(ins, key=lambda t: (abs((t.date - o.date).days), t.id))
                    if i.id not in used
                    and i.account_id != o.account_id
                    and abs((i.date - o.date).days) <= PAIR_WINDOW_DAYS
                ),
                None,
            )
            if match is not None:
                used.update((o.id, match.id))
                items.append(ReviewItem("possible_pair", _side(o, refs), _side(match, refs)))
    return items


def review_queue(session: Session, today: dt.date, limit: int = 50) -> Queue:
    """Uncertain transfers and possible pairs, newest first (``limit`` items, all counted)."""
    refs = account_refs(session)
    excluded = set(session.scalars(select(TransferExclusion.txn_id)))
    links = list(session.scalars(select(TransferLink)))
    busy = excluded | {i for link in links for i in (link.out_txn_id, link.in_txn_id) if i}
    undecided = [
        link
        for link in links
        if link.decided_by is None
        and link.rule != "manual"
        and link.rule not in NOT_REVIEWED
        and (link.in_txn_id is None or not link.confirmed)
        # Already decided "not a transfer": the link goes at the next rules run.
        and not ({link.out_txn_id, link.in_txn_id} & excluded)
    ]
    ids = {i for link in undecided for i in (link.out_txn_id, link.in_txn_id) if i}
    txns = {t.id: t for t in session.scalars(select(Transaction).where(Transaction.id.in_(ids)))}
    items = [
        ReviewItem(
            "one_sided" if link.in_txn_id is None else "unconfirmed",
            _side(txns[link.out_txn_id], refs),
            None if link.in_txn_id is None else _side(txns[link.in_txn_id], refs),
            link_id=link.id,
            rule=link.rule,
        )
        for link in undecided
        if link.out_txn_id in txns and txns[link.out_txn_id].removed_at is None
    ]
    items += _possible_pairs(session, today, refs, busy)
    items.sort(key=lambda i: (i.date, i.out.txn_id), reverse=True)
    counts: dict[str, int] = defaultdict(int)
    for i in items:
        counts[i.kind] += 1
    return Queue(items=items[:limit], total=len(items), counts=dict(counts))


def side_dict(side: Side) -> dict[str, Any]:
    """A side as plain data (callers put ``text`` under untrusted_text / plain text)."""
    return {
        "txn_id": side.txn_id,
        "date": side.date.isoformat(),
        "amount_cents": side.amount_cents,
        "account": None if side.account is None else str(side.account),
        "text": side.text,
    }
