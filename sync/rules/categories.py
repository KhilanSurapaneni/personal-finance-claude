"""Big-bucket categorization (CLAUDE.md §6.3). No LLM, no per-merchant taxonomy.

**Currently switched off** (``ENABLE_CATEGORIES=0``, the default): the owner
wants to study real spending before choosing categories. While off, only
``kind`` is derived (``basic_kind``) and every bucket is ``Income`` or
``Everything else``; owner rules and the PFC bucket map below are kept as
plumbing for when categories are turned on.

Precedence for every transaction the transfer step hasn't claimed:

1. Owner rules (``category_rules``), enabled, lowest ``priority`` first.
   Every non-null condition must hold:
   - ``match_merchant``: case-insensitive substring of merchant name or raw description
   - ``match_pfc``: equals Plaid's primary or detailed category
   - ``match_account_id``: that account only
   - ``min_cents`` / ``max_cents``: bounds on the amount's **magnitude**
   Rules for the ``Income`` bucket only match money coming in, so "INTEREST"
   can't turn a loan interest charge into income.
2. Built-in Plaid category map (INCOME, TRAVEL, rent).
3. ``Everything else``.

``kind`` follows from bucket and direction: ``Income`` bucket → ``income``;
otherwise money out → ``spend`` and money in → ``refund`` (so a refunded
flight nets against Travel spend in ``v_monthly_cash_flow``).

``Transfers`` / ``Investments`` belong to the transfer step and can't be the
target of a category rule; use a manual transfer link instead.
"""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass, field
from typing import Protocol

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from db.models import BUCKETS, CategoryRule, Transaction

log = logging.getLogger(__name__)

DEFAULT_BUCKET = "Everything else"
TRANSFER_OWNED_KINDS = frozenset({"transfer", "investment"})
RULE_FORBIDDEN_BUCKETS = frozenset({"Transfers", "Investments"})
RULE_BUCKETS = tuple(b for b in BUCKETS if b not in RULE_FORBIDDEN_BUCKETS)

# Plaid personal finance categories → buckets. Detailed beats primary.
PFC_DETAILED_BUCKET = {"RENT_AND_UTILITIES_RENT": "Rent"}
PFC_PRIMARY_BUCKET = {"INCOME": "Income", "TRAVEL": "Travel"}

# Seeded into category_rules on first `db upgrade` so the owner can see, edit
# or disable them. Priority 100+ leaves room for owner rules to win.
# Owner-specific rules (landlord → Rent, university bursar → Tuition) are
# added with `sync.cli rules add`.
DEFAULT_RULES: tuple[dict[str, str | int], ...] = (
    {"priority": 100, "bucket": "Income", "match_merchant": "PAYROLL", "note": "paychecks"},
    {"priority": 101, "bucket": "Income", "match_merchant": "DIRECT DEP", "note": "paychecks"},
    {"priority": 102, "bucket": "Income", "match_merchant": "DIR DEP", "note": "paychecks"},
    {"priority": 103, "bucket": "Income", "match_merchant": "GUSTO PAY", "note": "Gusto payroll"},
    {"priority": 110, "bucket": "Income", "match_merchant": "INTRST PYMNT", "note": "interest"},
    {"priority": 111, "bucket": "Income", "match_merchant": "INTEREST PAID", "note": "interest"},
    {"priority": 120, "bucket": "Travel", "match_merchant": "AIRBNB", "note": "lodging"},
    {"priority": 121, "bucket": "Travel", "match_merchant": "EXPEDIA", "note": "travel booking"},
    {"priority": 122, "bucket": "Travel", "match_pfc": "TRAVEL", "note": "Plaid travel category"},
    {"priority": 130, "bucket": "Rent", "match_pfc": "RENT_AND_UTILITIES_RENT", "note": "rent"},
)


class Classifiable(Protocol):
    """The transaction fields categorization reads."""

    account_id: int
    amount_cents: int
    merchant_name: str | None
    raw_name: str | None
    plaid_pfc_primary: str | None
    plaid_pfc_detailed: str | None


class InvalidRuleError(ValueError):
    """A category rule that can't be applied safely."""


@dataclass(frozen=True)
class Rule:
    """An enabled owner rule, validated."""

    id: int
    priority: int
    bucket: str
    match_merchant: str | None = None
    match_pfc: str | None = None
    match_account_id: int | None = None
    min_cents: int | None = None
    max_cents: int | None = None

    def __post_init__(self) -> None:
        validate_rule(
            self.bucket,
            self.match_merchant,
            self.match_pfc,
            self.match_account_id,
            self.min_cents,
            self.max_cents,
        )

    def matches(self, t: Classifiable) -> bool:
        """All non-null conditions hold."""
        if self.bucket == "Income" and t.amount_cents >= 0:
            return False
        if self.match_merchant is not None:
            needle = self.match_merchant.casefold()
            haystacks = (t.merchant_name or "", t.raw_name or "")
            if not any(needle in h.casefold() for h in haystacks):
                return False
        if self.match_pfc is not None and self.match_pfc not in (
            t.plaid_pfc_primary,
            t.plaid_pfc_detailed,
        ):
            return False
        if self.match_account_id is not None and t.account_id != self.match_account_id:
            return False
        magnitude = abs(t.amount_cents)
        if self.min_cents is not None and magnitude < self.min_cents:
            return False
        return not (self.max_cents is not None and magnitude > self.max_cents)


def validate_rule(
    bucket: str,
    match_merchant: str | None,
    match_pfc: str | None,
    match_account_id: int | None,
    min_cents: int | None,
    max_cents: int | None,
) -> None:
    """Raise ``InvalidRuleError`` for rules that would misclassify broadly."""
    if bucket not in RULE_BUCKETS:
        raise InvalidRuleError(
            f"bucket must be one of {', '.join(RULE_BUCKETS)}"
            " (transfers and investments come from transfer matching)"
        )
    if match_merchant is not None and not match_merchant.strip():
        raise InvalidRuleError("match_merchant can't be blank")
    if match_merchant is None and match_pfc is None and match_account_id is None:
        raise InvalidRuleError("a rule needs a merchant, PFC or account condition")
    for value in (min_cents, max_cents):
        if value is not None and value < 0:
            raise InvalidRuleError("amount bounds are magnitudes and can't be negative")
    if min_cents is not None and max_cents is not None and min_cents > max_cents:
        raise InvalidRuleError("min_cents is greater than max_cents")


def kind_for(bucket: str, amount_cents: int) -> str:
    """Derive ``kind`` from bucket and direction (positive = money out)."""
    if bucket == "Income":
        return "income"
    return "spend" if amount_cents >= 0 else "refund"


def default_bucket(t: Classifiable) -> str:
    """Bucket from Plaid's category alone.

    Money in that Plaid labels a transfer but that transfer matching didn't
    pair with one of the owner's accounts (Zelle from a person, a wire, a
    mobile check deposit) is income: under the two-sides rule it came from
    outside. Unpaired transfer-labeled money out is ordinary spending.
    """
    if t.plaid_pfc_detailed in PFC_DETAILED_BUCKET:
        return PFC_DETAILED_BUCKET[t.plaid_pfc_detailed]
    if t.plaid_pfc_primary == "TRANSFER_IN" and t.amount_cents < 0:
        return "Income"
    bucket = PFC_PRIMARY_BUCKET.get(t.plaid_pfc_primary or "", DEFAULT_BUCKET)
    if bucket == "Income" and t.amount_cents >= 0:
        return DEFAULT_BUCKET  # money out labeled INCOME (e.g. a payroll reversal)
    return bucket


def basic_kind(t: Classifiable) -> tuple[str, str]:
    """Categories off: income only from Plaid's INCOME label (money in); else spend/refund."""
    bucket = "Income" if default_bucket(t) == "Income" else DEFAULT_BUCKET
    return kind_for(bucket, t.amount_cents), bucket


def classify(t: Classifiable, rules: list[Rule]) -> tuple[str, str, int | None]:
    """Return (kind, bucket, id of the winning rule or None). ``rules`` must be sorted."""
    for rule in rules:
        if rule.matches(t):
            return kind_for(rule.bucket, t.amount_cents), rule.bucket, rule.id
    bucket = default_bucket(t)
    return kind_for(bucket, t.amount_cents), bucket, None


def load_rules(session: Session) -> list[Rule]:
    """Enabled rules in precedence order. Invalid rows are skipped with a warning."""
    rules: list[Rule] = []
    for row in session.scalars(
        select(CategoryRule)
        .where(CategoryRule.enabled.is_(True))
        .order_by(CategoryRule.priority, CategoryRule.id)
    ):
        try:
            rules.append(
                Rule(
                    id=row.id,
                    priority=row.priority,
                    bucket=row.bucket,
                    match_merchant=row.match_merchant,
                    match_pfc=row.match_pfc,
                    match_account_id=row.match_account_id,
                    min_cents=row.min_cents,
                    max_cents=row.max_cents,
                )
            )
        except InvalidRuleError as exc:
            log.warning("Skipping category rule %s: %s", row.id, exc)
    return rules


def _live(session: Session) -> list[Transaction]:
    return list(session.scalars(select(Transaction).where(Transaction.removed_at.is_(None))))


@dataclass
class CategorySummary:
    """What a categorization run did."""

    by_bucket: Counter[str] = field(default_factory=Counter)
    by_rule: Counter[int] = field(default_factory=Counter)
    changed: int = 0


def apply_categories(
    session: Session, rules: list[Rule] | None = None, *, enabled: bool = True
) -> CategorySummary:
    """Classify every live transaction the transfer step hasn't claimed. Caller commits.

    ``enabled=False`` derives ``kind`` only (see ``basic_kind``); rules are ignored.
    """
    if enabled:
        rules = load_rules(session) if rules is None else rules
    summary = CategorySummary()
    for t in _live(session):
        if t.kind in TRANSFER_OWNED_KINDS:
            continue
        if enabled:
            kind, bucket, rule_id = classify(t, rules or [])
        else:
            (kind, bucket), rule_id = basic_kind(t), None
        if (t.kind, t.bucket) != (kind, bucket):
            t.kind, t.bucket = kind, bucket
            summary.changed += 1
        summary.by_bucket[bucket] += 1
        if rule_id is not None:
            summary.by_rule[rule_id] += 1
    session.flush()
    return summary


def seed_default_rules(session: Session) -> int:
    """Insert ``DEFAULT_RULES`` if the table is empty. Returns rows inserted. Caller commits."""
    if session.scalar(select(func.count(CategoryRule.id))):
        return 0
    for spec in DEFAULT_RULES:
        session.add(CategoryRule(**spec))
    session.flush()
    return len(DEFAULT_RULES)
