"""Transfer matching (CLAUDE.md §6.1). The rule that keeps every answer honest.

Money moving between the owner's own accounts is not spending or income. If a
$1,200 card payment from checking were counted as spending *and* the $1,200 of
purchases on the card were too, every total would be wrong. These rules find
such movements and mark both sides ``kind = transfer`` (or ``investment`` for
brokerage contributions) with a ``transfer_links`` row.

**A transfer needs both sides.** It's a transfer only
when the opposite transaction exists in another of the owner's connected
accounts. One-sided money movement (Zelle to a person, a wire, a payment to a
card that isn't linked yet, a Venmo cash-out before Venmo is linked) is
ordinary income or spending. Linking the other account later turns it into a
pair automatically, because every run recomputes the whole ledger.

Rules run in order; a transaction claimed by an earlier rule is never reused:

1. **card_payment** (high): depository outflow <-> credit-account inflow, same
   absolute amount, within 5 days, and the card side reads like a payment
   (transfer/loan PFC, or an issuer descriptor such as "PAYMENT - THANK YOU").
   A merchant refund on the card never qualifies.
2. **p2p** (high): a bank row described as a P2P wallet transfer, paired with
   the opposite row on the wallet account.
2b. **p2p_funding** (high, one-sided link): a bank or card outflow mentioning
   a wallet that *funded* a payment made in the linked wallet account (same
   amount, wallet row up to 5 days before the bank row or 1 day after).
   Wallets show only the payment (no funding inflow), so without
   this the money is spent twice. Only the bank/card row becomes ``transfer``;
   the wallet-side payment stays as the spend because it names who was paid.
2c. **p2p_cashout_before_history** (medium, one-sided): a wallet
   cash-out to a bank ("Standard transfer",
   "Money Transfer to <bank>", with a transfer PFC) dated before some linked
   bank account's history begins, so its bank side can't exist in the data
   (Plaid can return only a few months for some banks). Needs at least one linked
   bank account; later unpaired cash-outs stay spend (two-sides rule).
3. **brokerage** (high if paired, else medium): depository outflow <-> investment
   account inflow (same amount, within 5 days, brokerage-name/transfer signal).
   Exception to the two-sides rule: a one-sided brokerage-name + transfer-PFC
   outflow is still ``kind = investment`` (reported as invested, not hidden).
4. **internal** (high): same institution, **different bank (depository)
   accounts**, opposite signs, same amount, same or next day, transfer PFC on either side.

5. **card_payment_one_sided** (medium): money in
   on a credit account that reads as a bill payment (Plaid's card-payment PFC
   or an issuer descriptor) and found no bank side, e.g. because the paying
   account's history starts later or it isn't linked. It's ``transfer``, never
   a refund: the card's purchases are already the spend, and the payment only
   settles them. Merchant refunds don't read as payments and stay refunds.

Wallet, issuer and brokerage names come from ``common.ledger_rules`` (Venmo,
PayPal, the big US card issuers and Fidelity by default; LEDGER_RULES_FILE
overrides them).

Never matches on amount alone: every pair needs a date window *and* a
transfer-ish signal. The functions here are pure (no DB) so every rule is
unit-tested with realistic descriptors and near-misses.

Link storage: for a pair, ``out_txn_id`` is the positive (money-out) side and
``in_txn_id`` the negative side. For a one-sided link, ``out_txn_id`` holds the
only transaction (whatever its sign) and ``in_txn_id`` is NULL.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from common.ledger_rules import current_rules

CARD_WINDOW_DAYS = 5
P2P_WINDOW_DAYS = 5
BROKERAGE_WINDOW_DAYS = 5
INTERNAL_WINDOW_DAYS = 1

TRANSFER_PRIMARY = frozenset({"TRANSFER_IN", "TRANSFER_OUT"})
CARD_PAYMENT_DETAILED = frozenset({"LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"})
# Rule 1 also accepts any LOAN_PAYMENTS primary, because the counterparty is a
# credit account; elsewhere loan payments (mortgage, student loan) stay spending.
CARD_SIGNAL_PRIMARY = frozenset({"TRANSFER_IN", "TRANSFER_OUT", "LOAN_PAYMENTS"})

# Card payments never describe themselves as purchases; merchant names do.
PURCHASE_WORDS = re.compile(r"\b(?:PURCHASE|POS|DEBIT\s+CARD)\b")
FUNDING_BEFORE_DAYS = 5  # wallet payment up to this many days before the bank debit
FUNDING_AFTER_DAYS = 1  # ...or this many days after

# Issuer names, wallet names and brokerage names come from the install's ledger
# rules config (common/ledger_rules.py): defaults, or LEDGER_RULES_FILE.


def is_issuer_payment(text: str) -> bool:
    """True if ``text`` reads like a payment to a card issuer."""
    return bool(current_rules().issuer_payment.search(text)) and not PURCHASE_WORDS.search(text)


INVESTMENT_TYPES = frozenset({"investment", "brokerage"})


@dataclass(frozen=True)
class Candidate:
    """A live ledger transaction as the matcher sees it."""

    id: int
    account_id: int
    account_type: str
    institution_key: str
    institution_name: str
    date: dt.date
    amount_cents: int
    text: str  # upper-cased merchant + raw description
    pfc_primary: str | None = None
    pfc_detailed: str | None = None

    @property
    def is_out(self) -> bool:
        return self.amount_cents > 0

    @property
    def transfer_pfc(self) -> bool:
        return self.pfc_primary in TRANSFER_PRIMARY or self.pfc_detailed in CARD_PAYMENT_DETAILED

    @property
    def at_p2p(self) -> bool:
        return bool(current_rules().p2p_wallet.search(self.institution_name.upper()))


@dataclass(frozen=True)
class Match:
    """One transfer link the rules want to exist."""

    out_id: int
    in_id: int | None
    rule: str
    confidence: str
    kind: str  # "transfer" or "investment"

    @property
    def confirmed(self) -> bool:
        return self.confidence != "low"

    @property
    def ids(self) -> tuple[int, ...]:
        return (self.out_id,) if self.in_id is None else (self.out_id, self.in_id)


def candidate_text(merchant: str | None, raw: str | None) -> str:
    """Normalized text the patterns run against."""
    return " ".join(p for p in (merchant, raw) if p).upper()


def _days(a: Candidate, b: Candidate) -> int:
    return abs((a.date - b.date).days)


def _pair(
    outs: Iterable[Candidate],
    ins: Iterable[Candidate],
    claimed: set[int],
    max_days: int,
    ok: Callable[[Candidate, Candidate], bool],
) -> list[tuple[Candidate, Candidate]]:
    """Greedy deterministic pairing: each out takes the closest-dated valid in."""
    by_amount: dict[int, list[Candidate]] = defaultdict(list)
    for c in ins:
        by_amount[-c.amount_cents].append(c)
    pairs: list[tuple[Candidate, Candidate]] = []
    for out in sorted(outs, key=lambda c: (c.date, c.id)):
        if out.id in claimed:
            continue
        options = [
            c
            for c in by_amount.get(out.amount_cents, [])
            if c.id not in claimed
            and c.id != out.id
            and c.account_id != out.account_id
            and _days(out, c) <= max_days
            and ok(out, c)
        ]
        if not options:
            continue
        best = min(options, key=lambda c: (_days(out, c), c.id))
        claimed.update((out.id, best.id))
        pairs.append((out, best))
    return pairs


def _rule_card_payment(cands: list[Candidate], claimed: set[int]) -> list[Match]:
    def card_side_is_payment(c: Candidate) -> bool:
        return (
            c.pfc_primary in CARD_SIGNAL_PRIMARY
            or c.transfer_pfc
            or bool(current_rules().issuer_payment.search(c.text))
        )

    outs = [c for c in cands if c.account_type == "depository" and c.is_out]
    ins = [c for c in cands if c.account_type == "credit" and not c.is_out]
    pairs = _pair(outs, ins, claimed, CARD_WINDOW_DAYS, lambda o, i: card_side_is_payment(i))
    return [Match(o.id, i.id, "card_payment", "high", "transfer") for o, i in pairs]


def _rule_p2p(cands: list[Candidate], claimed: set[int]) -> list[Match]:
    bank = [
        c
        for c in cands
        if c.account_type == "depository"
        and not c.at_p2p
        and current_rules().p2p_bank.search(c.text)
    ]
    p2p_side = [c for c in cands if c.at_p2p]
    matches: list[Match] = []
    # Pair bank->wallet (bank out) and wallet->bank (wallet out) separately.
    for o, i in _pair(
        [b for b in bank if b.is_out],
        [p for p in p2p_side if not p.is_out],
        claimed,
        P2P_WINDOW_DAYS,
        lambda o, i: True,
    ):
        matches.append(Match(o.id, i.id, "p2p", "high", "transfer"))
    for o, i in _pair(
        [p for p in p2p_side if p.is_out],
        [b for b in bank if not b.is_out],
        claimed,
        P2P_WINDOW_DAYS,
        lambda o, i: True,
    ):
        matches.append(Match(o.id, i.id, "p2p", "high", "transfer"))
    return matches  # unpaired bank-side rows stay income/spend (two-sides rule)


def _rule_p2p_funding(cands: list[Candidate], claimed: set[int]) -> list[Match]:
    funders = [
        c
        for c in cands
        if c.account_type in ("depository", "credit")
        and not c.at_p2p
        and c.is_out
        and current_rules().p2p_wallet.search(c.text)
    ]
    payments = [c for c in cands if c.at_p2p and c.is_out]
    matches: list[Match] = []
    for bank in sorted(funders, key=lambda c: (c.date, c.id)):
        if bank.id in claimed:
            continue
        options = [
            p
            for p in payments
            if p.id not in claimed
            and p.amount_cents == bank.amount_cents
            and -FUNDING_BEFORE_DAYS <= (p.date - bank.date).days <= FUNDING_AFTER_DAYS
        ]
        if not options:
            continue
        best = min(options, key=lambda p: (_days(bank, p), p.id))
        claimed.update((bank.id, best.id))  # the payment can fund only one debit
        matches.append(Match(bank.id, None, "p2p_funding", "high", "transfer"))
    return matches


def _rule_p2p_cashout_before_history(cands: list[Candidate], claimed: set[int]) -> list[Match]:
    first_seen: dict[int, dt.date] = {}
    for c in cands:
        if c.account_type == "depository" and not c.at_p2p:
            first_seen[c.account_id] = min(c.date, first_seen.get(c.account_id, c.date))
    if not first_seen:
        return []  # no bank linked: a cash-out is one-sided money out (two-sides rule)
    history_starts = max(first_seen.values())  # before this, some bank's side is missing
    matches: list[Match] = []
    for c in sorted(cands, key=lambda c: (c.date, c.id)):
        if (
            c.id not in claimed
            and c.at_p2p
            and c.is_out
            and c.transfer_pfc
            and c.date < history_starts
            and current_rules().p2p_cashout.search(c.text)
        ):
            claimed.add(c.id)
            matches.append(Match(c.id, None, "p2p_cashout_before_history", "medium", "transfer"))
    return matches


def _rule_brokerage(cands: list[Candidate], claimed: set[int]) -> list[Match]:
    def signal(o: Candidate, i: Candidate) -> bool:
        broker = current_rules().brokerage
        return bool(broker.search(o.text) or broker.search(i.text)) or (
            o.transfer_pfc or i.transfer_pfc
        )

    outs = [c for c in cands if c.account_type == "depository" and c.is_out]
    ins = [c for c in cands if c.account_type in INVESTMENT_TYPES and not c.is_out]
    matches = [
        Match(o.id, i.id, "brokerage", "high", "investment")
        for o, i in _pair(outs, ins, claimed, BROKERAGE_WINDOW_DAYS, signal)
    ]
    for c in sorted(cands, key=lambda c: (c.date, c.id)):
        if (
            c.id not in claimed
            and c.account_type == "depository"
            and c.is_out
            and c.transfer_pfc
            and current_rules().brokerage.search(c.text)
        ):
            claimed.add(c.id)
            matches.append(Match(c.id, None, "brokerage", "medium", "investment"))
    return matches


def _rule_internal(cands: list[Candidate], claimed: set[int]) -> list[Match]:
    # Bank accounts only (checking <-> savings): card payments are rule 1's job,
    # and a card refund must never pair with a same-bank Zelle of equal size.
    outs = [c for c in cands if c.is_out and c.account_type == "depository"]
    ins = [c for c in cands if not c.is_out and c.account_type == "depository"]
    pairs = _pair(
        outs,
        ins,
        claimed,
        INTERNAL_WINDOW_DAYS,
        lambda o, i: (
            o.institution_key == i.institution_key
            and o.account_id != i.account_id
            and (o.transfer_pfc or i.transfer_pfc)
        ),
    )
    return [Match(o.id, i.id, "internal", "high", "transfer") for o, i in pairs]


def _rule_card_payment_one_sided(cands: list[Candidate], claimed: set[int]) -> list[Match]:
    matches: list[Match] = []
    for c in sorted(cands, key=lambda c: (c.date, c.id)):
        if (
            c.id not in claimed
            and c.account_type == "credit"
            and not c.is_out
            and (c.pfc_detailed in CARD_PAYMENT_DETAILED or is_issuer_payment(c.text))
        ):
            claimed.add(c.id)
            matches.append(Match(c.id, None, "card_payment_one_sided", "medium", "transfer"))
    return matches


RULES: tuple[Callable[[list[Candidate], set[int]], list[Match]], ...] = (
    _rule_card_payment,
    _rule_p2p,
    _rule_p2p_funding,
    _rule_p2p_cashout_before_history,
    _rule_brokerage,
    _rule_internal,
    _rule_card_payment_one_sided,  # last: only after every pairing rule had its chance
)


def match_transfers(cands: Iterable[Candidate], already_claimed: Iterable[int] = ()) -> list[Match]:
    """Run every rule in order. ``already_claimed`` ids (e.g. manual links) are skipped."""
    pool = [c for c in cands if c.amount_cents != 0]
    claimed = set(already_claimed)
    matches: list[Match] = []
    for rule in RULES:
        matches.extend(rule(pool, claimed))
    return matches
