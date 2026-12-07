"""Apply transfer matching to the database.

Runs over the **whole live ledger** every time (a few thousand rows is cheap),
which makes it idempotent and self-healing: if Plaid modifies or removes one
side of a pair, the next run re-evaluates it.

Ownership rules, so this step and the category step never fight:
- This step owns ``kind`` in {transfer, investment} and the ``Transfers`` /
  ``Investments`` buckets for the rows it claims.
- Rows it previously claimed but no longer does get ``kind``/``bucket`` reset
  to NULL; the category step (Chunk 7) then classifies them normally.
- Owner decisions (Phase 5, ``db.transfer_decisions``) are never touched:
  links with ``decided_by`` set (confirmed, or ``rule = 'manual'`` pairs) stay
  as they are and their transactions are never re-matched; transactions in
  ``transfer_exclusions`` are never paired at all.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from db.models import Account, Institution, Item, Transaction, TransferExclusion, TransferLink
from db.transfer_decisions import account_types
from sync.rules.transfers import (
    INVESTMENT_TYPES,
    Candidate,
    Match,
    candidate_text,
    match_transfers,
)

MANUAL_RULE = "manual"
KIND_BUCKET = {"transfer": "Transfers", "investment": "Investments"}


@dataclass
class TransferSummary:
    """What a run changed (no transaction details)."""

    links_by_rule: Counter[str] = field(default_factory=Counter)
    created: int = 0
    deleted: int = 0
    reclassified: int = 0
    released: int = 0
    low_confidence: int = 0

    @property
    def unconfirmed(self) -> int:
        return self.low_confidence


def load_candidates(session: Session) -> list[Candidate]:
    """Live transactions: not removed, not a pending row already replaced by a posted one."""
    rows = session.execute(
        select(
            Transaction.id,
            Transaction.account_id,
            Account.type,
            Institution.plaid_institution_id,
            Institution.name,
            Transaction.date,
            Transaction.amount_cents,
            Transaction.merchant_name,
            Transaction.raw_name,
            Transaction.plaid_pfc_primary,
            Transaction.plaid_pfc_detailed,
            Transaction.pending,
            Transaction.plaid_transaction_id,
            Transaction.pending_transaction_id,
        )
        .join(Account, Account.id == Transaction.account_id)
        .join(Item, Item.id == Account.item_id)
        .join(Institution, Institution.id == Item.institution_id)
        .where(Transaction.removed_at.is_(None))
    ).all()
    replaced = {r.pending_transaction_id for r in rows if r.pending_transaction_id}
    return [
        Candidate(
            id=r.id,
            account_id=r.account_id,
            account_type=r.type,
            institution_key=r.plaid_institution_id,
            institution_name=r.name,
            date=r.date,
            amount_cents=r.amount_cents,
            text=candidate_text(r.merchant_name, r.raw_name),
            pfc_primary=r.plaid_pfc_primary,
            pfc_detailed=r.plaid_pfc_detailed,
        )
        for r in rows
        if not (r.pending and r.plaid_transaction_id in replaced)
    ]


def _decided(link: TransferLink) -> bool:
    """The owner's link: confirmed by them, or paired by them."""
    return link.decided_by is not None or link.rule == MANUAL_RULE


def _decided_kind(link: TransferLink, side_types: list[str]) -> str:
    """Brokerage contributions stay investments; everything else is a transfer."""
    if link.rule == "brokerage" or any(t in INVESTMENT_TYPES for t in side_types):
        return "investment"
    return "transfer"


def apply_transfer_rules(session: Session) -> TransferSummary:
    """Recompute transfer links and kinds. The caller commits."""
    summary = TransferSummary()
    links = list(session.scalars(select(TransferLink)))
    manual = [link for link in links if _decided(link)]
    manual_ids = {i for link in manual for i in (link.out_txn_id, link.in_txn_id) if i}
    excluded = set(session.scalars(select(TransferExclusion.txn_id)))

    wanted = match_transfers(load_candidates(session), already_claimed=manual_ids | excluded)
    wanted_by_key: dict[tuple[int, int | None, str], Match] = {
        (m.out_id, m.in_id, m.rule): m for m in wanted
    }

    # Diff against existing automatic links (keeps ids stable across runs).
    existing_auto = {
        (link.out_txn_id, link.in_txn_id, link.rule): link for link in links if not _decided(link)
    }
    stale = [link.id for key, link in existing_auto.items() if key not in wanted_by_key]
    if stale:
        session.execute(delete(TransferLink).where(TransferLink.id.in_(stale)))
        session.flush()  # free unique out/in slots before inserting replacements
    summary.deleted = len(stale)
    for key, match in wanted_by_key.items():
        link = existing_auto.get(key)
        if link is None:
            session.add(
                TransferLink(
                    out_txn_id=match.out_id,
                    in_txn_id=match.in_id,
                    rule=match.rule,
                    confidence=match.confidence,
                    confirmed=match.confirmed,
                )
            )
            summary.created += 1
        else:
            link.confidence = match.confidence
            link.confirmed = match.confirmed
        summary.links_by_rule[match.rule] += 1
        if match.confidence == "low":
            summary.low_confidence += 1

    # Kinds and buckets.
    target: dict[int, str] = {i: m.kind for m in wanted for i in m.ids}
    types = account_types(session, sorted(manual_ids))
    for link in manual:
        sides = [i for i in (link.out_txn_id, link.in_txn_id) if i]
        for i in sides:
            target[i] = _decided_kind(link, [types.get(t, "") for t in sides])
    owned = set(KIND_BUCKET)
    for txn in session.scalars(
        select(Transaction).where((Transaction.id.in_(target)) | (Transaction.kind.in_(owned)))
    ):
        kind = target.get(txn.id)
        if kind is not None:
            if txn.kind != kind or txn.bucket != KIND_BUCKET[kind]:
                txn.kind, txn.bucket = kind, KIND_BUCKET[kind]
                summary.reclassified += 1
        elif txn.kind in owned:
            txn.kind, txn.bucket = None, None  # categories will classify it
            summary.released += 1
    session.flush()
    return summary


def check_invariants(session: Session) -> list[str]:
    """Ledger invariants (§6.5). Returns human-readable violations (empty = OK)."""
    problems: list[str] = []
    amounts = dict(session.execute(select(Transaction.id, Transaction.amount_cents)).all())
    kinds = dict(session.execute(select(Transaction.id, Transaction.kind)).all())
    seen: Counter[int] = Counter()
    for link in session.scalars(select(TransferLink)):
        seen[link.out_txn_id] += 1
        if link.in_txn_id is not None:
            seen[link.in_txn_id] += 1
            out_amt, in_amt = amounts[link.out_txn_id], amounts[link.in_txn_id]
            if not (out_amt > 0 > in_amt and out_amt == -in_amt):
                problems.append(f"link {link.id}: sides are not opposite and equal")
        for tid in (link.out_txn_id, link.in_txn_id):
            if tid is not None and kinds.get(tid) not in KIND_BUCKET:
                problems.append(f"link {link.id}: txn {tid} is linked but kind={kinds.get(tid)}")
    problems += [f"txn {tid} is in {n} transfer links" for tid, n in seen.items() if n > 1]
    return problems
