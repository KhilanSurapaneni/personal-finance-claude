"""ORM models for the ledger (Phase 1 tables).

Conventions (CLAUDE.md §5):
- Money is integer cents in ``*_cents`` columns. Never floats.
- Sign follows Plaid: positive = money out of the account, negative = money in.
- Dates are calendar dates (stored ISO ``YYYY-MM-DD``); timestamps are UTC-aware.
- Enumerations are strings guarded by CHECK constraints (portable to Postgres).
- ``items`` has **no access-token column**. Tokens live in the OS secret store,
  keyed by ``items.id`` (§7.1).
"""

from __future__ import annotations

import datetime as dt
from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
)
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

# Allowed values for string-enum columns. Shared with rules and tests.
ITEM_STATUSES = ("ok", "needs_attention", "revoked")
TXN_KINDS = ("spend", "income", "transfer", "investment", "refund")
BUCKETS = ("Rent", "Tuition", "Travel", "Income", "Investments", "Transfers", "Everything else")
CONFIDENCES = ("high", "medium", "low")
DECIDERS = ("owner", "claude")  # who made a ledger decision (Phase 5)
PLAID_ENVS = ("sandbox", "production")
# plaid: synced through Plaid. csv: imported from a file (no token, no Plaid sync, no slot).
ITEM_SOURCES = ("plaid", "csv")
ACCOUNT_TYPES = ("depository", "credit", "loan", "investment", "brokerage", "other")


def _utcnow() -> datetime:
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator[datetime]):
    """Timezone-aware UTC timestamps on every backend.

    SQLite drops tzinfo on read; this re-attaches UTC. Naive datetimes are
    rejected on write so local-time bugs can't slip into the ledger.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime; use an aware datetime (UTC)")
        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _in(column: str, values: tuple[str, ...]) -> str:
    quoted = ", ".join(f"'{v}'" for v in values)
    return f"{column} IN ({quoted})"


# Deterministic constraint names so Alembic batch migrations work on SQLite.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Declarative base with a shared naming convention."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class TimestampMixin:
    """``created_at`` / ``updated_at`` on every table."""

    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=_utcnow, onupdate=_utcnow, nullable=False
    )


class Institution(TimestampMixin, Base):
    """A financial institution as known to Plaid."""

    __tablename__ = "institutions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    plaid_institution_id: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(200))


class Item(TimestampMixin, Base):
    """A Plaid Item (one login at one institution). No access token stored here."""

    __tablename__ = "items"
    __table_args__ = (
        CheckConstraint(_in("status", ITEM_STATUSES), name="status"),
        CheckConstraint(_in("plaid_env", PLAID_ENVS), name="plaid_env"),
        CheckConstraint(_in("source", ITEM_SOURCES), name="source"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    institution_id: Mapped[int] = mapped_column(ForeignKey("institutions.id"), index=True)
    plaid_item_id: Mapped[str] = mapped_column(String(64), unique=True)
    # Which Plaid environment issued this Item. One database never mixes environments.
    plaid_env: Mapped[str] = mapped_column(String(16))
    source: Mapped[str] = mapped_column(String(10), default="plaid", server_default="plaid")
    status: Mapped[str] = mapped_column(String(20), default="ok")
    transactions_cursor: Mapped[str | None] = mapped_column(Text)
    products: Mapped[list[str]] = mapped_column(JSON, default=list)
    consented_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # When the bank's data-sharing consent runs out (Plaid /item/get); None = no expiry.
    consent_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_synced_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # Plaid error_code only (e.g. ITEM_LOGIN_REQUIRED). Never request/response bodies.
    last_error: Mapped[str | None] = mapped_column(String(100))


class Account(TimestampMixin, Base):
    """An account under an Item. Only the last-4 mask is stored."""

    __tablename__ = "accounts"
    __table_args__ = (
        CheckConstraint(_in("type", ACCOUNT_TYPES), name="type"),
        CheckConstraint("mask IS NULL OR length(mask) <= 4", name="mask_len"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id"), index=True)
    plaid_account_id: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    official_name: Mapped[str | None] = mapped_column(String(200))
    # Owner-chosen name shown instead of ``name`` (Plaid's, e.g. "Personal Profile").
    display_name: Mapped[str | None] = mapped_column(String(60))
    mask: Mapped[str | None] = mapped_column(String(4))
    type: Mapped[str] = mapped_column(String(20))
    subtype: Mapped[str | None] = mapped_column(String(40))
    iso_currency: Mapped[str] = mapped_column(String(3), default="USD")
    is_hidden: Mapped[bool] = mapped_column(Boolean, default=False)


class Transaction(TimestampMixin, Base):
    """A Plaid transaction. Soft-deleted via ``removed_at`` when Plaid removes it."""

    __tablename__ = "transactions"
    __table_args__ = (
        CheckConstraint(f"kind IS NULL OR {_in('kind', TXN_KINDS)}", name="kind"),
        CheckConstraint(f"bucket IS NULL OR {_in('bucket', BUCKETS)}", name="bucket"),
        Index("ix_transactions_account_date", "account_id", "date"),
        Index("ix_transactions_date", "date"),
        Index("ix_transactions_pending_transaction_id", "pending_transaction_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"))
    plaid_transaction_id: Mapped[str] = mapped_column(String(64), unique=True)
    date: Mapped[dt.date]
    authorized_date: Mapped[dt.date | None]
    amount_cents: Mapped[int] = mapped_column(BigInteger)
    iso_currency: Mapped[str] = mapped_column(String(3), default="USD")
    merchant_name: Mapped[str | None] = mapped_column(String(200))
    raw_name: Mapped[str | None] = mapped_column(String(500))
    plaid_pfc_primary: Mapped[str | None] = mapped_column(String(64))
    plaid_pfc_detailed: Mapped[str | None] = mapped_column(String(128))
    payment_channel: Mapped[str | None] = mapped_column(String(20))
    pending: Mapped[bool] = mapped_column(Boolean, default=False)
    # Plaid ID of the pending txn this posted txn replaces (Plaid string ID, not our FK).
    pending_transaction_id: Mapped[str | None] = mapped_column(String(64))
    bucket: Mapped[str | None] = mapped_column(String(32))
    # NULL until rules run (same DB transaction as the sync in normal operation).
    kind: Mapped[str | None] = mapped_column(String(16))
    removed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class TransferLink(TimestampMixin, Base):
    """Links the two sides of a transfer between the owner's own accounts (§6.1).

    ``decided_by`` (Phase 5): set when the owner confirmed the link or paired
    the two sides themselves (``rule = 'manual'``), directly or by asking
    Claude. The matcher never changes or removes a decided link.
    """

    __tablename__ = "transfer_links"
    __table_args__ = (
        CheckConstraint(_in("confidence", CONFIDENCES), name="confidence"),
        CheckConstraint("in_txn_id IS NULL OR in_txn_id <> out_txn_id", name="distinct_sides"),
        CheckConstraint(f"decided_by IS NULL OR {_in('decided_by', DECIDERS)}", name="decided_by"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    out_txn_id: Mapped[int] = mapped_column(ForeignKey("transactions.id"), unique=True)
    in_txn_id: Mapped[int | None] = mapped_column(ForeignKey("transactions.id"), unique=True)
    rule: Mapped[str] = mapped_column(String(40))
    confidence: Mapped[str] = mapped_column(String(10))
    confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    decided_by: Mapped[str | None] = mapped_column(String(10))
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class TransferExclusion(TimestampMixin, Base):
    """A transaction the owner said is not a transfer (Phase 5).

    The matcher never pairs it again, so it counts as ordinary spending or
    income. Removing the row (undo) lets the rules decide again.
    """

    __tablename__ = "transfer_exclusions"
    __table_args__ = (CheckConstraint(_in("decided_by", DECIDERS), name="decided_by"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    txn_id: Mapped[int] = mapped_column(ForeignKey("transactions.id"), unique=True)
    decided_by: Mapped[str] = mapped_column(String(10))
    decided_at: Mapped[datetime] = mapped_column(UTCDateTime)


class RulesRequest(TimestampMixin, Base):
    """A request to re-run the ledger rules soon (Phase 5).

    Claude and the dashboard can't rewrite transactions; after a transfer
    decision they add a row here, and the ``sync`` daemon re-runs the rules
    (no Plaid call) within a minute and sets ``done_at``.
    """

    __tablename__ = "rules_requests"
    __table_args__ = (CheckConstraint(_in("requested_by", DECIDERS), name="requested_by"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    requested_by: Mapped[str] = mapped_column(String(10))
    requested_at: Mapped[datetime] = mapped_column(UTCDateTime)
    done_at: Mapped[datetime | None] = mapped_column(UTCDateTime, index=True)


class CategoryRule(TimestampMixin, Base):
    """Owner-editable rule mapping transactions to a bucket (§6.3). Lower priority wins."""

    __tablename__ = "category_rules"
    __table_args__ = (
        CheckConstraint(_in("bucket", BUCKETS), name="bucket"),
        CheckConstraint(
            "min_cents IS NULL OR max_cents IS NULL OR min_cents <= max_cents",
            name="amount_range",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    priority: Mapped[int] = mapped_column(Integer, index=True)
    # Case-insensitive substring match against merchant_name / raw_name.
    match_merchant: Mapped[str | None] = mapped_column(String(200))
    # Matches plaid_pfc_primary or plaid_pfc_detailed exactly.
    match_pfc: Mapped[str | None] = mapped_column(String(128))
    match_account_id: Mapped[int | None] = mapped_column(ForeignKey("accounts.id"))
    min_cents: Mapped[int | None] = mapped_column(BigInteger)
    max_cents: Mapped[int | None] = mapped_column(BigInteger)
    bucket: Mapped[str] = mapped_column(String(32))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    note: Mapped[str | None] = mapped_column(String(200))


class BalanceSnapshot(TimestampMixin, Base):
    """One balance reading per account per (owner-local) day; upserted on each sync."""

    __tablename__ = "balance_snapshots"

    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    date: Mapped[dt.date] = mapped_column(primary_key=True)
    current_cents: Mapped[int | None] = mapped_column(BigInteger)
    available_cents: Mapped[int | None] = mapped_column(BigInteger)
    limit_cents: Mapped[int | None] = mapped_column(BigInteger)


class Security(TimestampMixin, Base):
    """A security held or traded in an investment account (Plaid ``securities``).

    ``name`` comes from the institution (third-party text, shown as untrusted).
    """

    __tablename__ = "securities"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    plaid_security_id: Mapped[str] = mapped_column(String(64), unique=True)
    ticker: Mapped[str | None] = mapped_column(String(16))
    name: Mapped[str | None] = mapped_column(String(200))
    # Plaid: cash, cryptocurrency, derivative, equity, etf, fixed income, loan,
    # mutual fund, other.
    type: Mapped[str | None] = mapped_column(String(32))
    is_cash_equivalent: Mapped[bool] = mapped_column(Boolean, default=False)


class Holding(TimestampMixin, Base):
    """One position on one (owner-local) day; each sync replaces that day's rows.

    ``quantity`` is a share count, not money, so a float is fine there.
    ``cost_basis_cents`` is NULL when the institution doesn't report it.
    """

    __tablename__ = "holdings"

    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    security_id: Mapped[int] = mapped_column(ForeignKey("securities.id"), primary_key=True)
    date: Mapped[dt.date] = mapped_column(primary_key=True)
    quantity: Mapped[float] = mapped_column(Float)
    value_cents: Mapped[int] = mapped_column(BigInteger)
    cost_basis_cents: Mapped[int | None] = mapped_column(BigInteger)
    iso_currency: Mapped[str] = mapped_column(String(3), default="USD")


class InvestmentTxn(TimestampMixin, Base):
    """A buy, sell, dividend, contribution, fee... in an investment account.

    ``amount_cents`` follows Plaid: positive = cash out of the account (a buy,
    a fee), negative = cash in (a sale, a dividend, a contribution). ``name``
    is the institution's description (third-party text).
    """

    __tablename__ = "investment_txns"
    __table_args__ = (Index("ix_investment_txns_account_date", "account_id", "date"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"))
    security_id: Mapped[int | None] = mapped_column(ForeignKey("securities.id"))
    plaid_investment_transaction_id: Mapped[str] = mapped_column(String(64), unique=True)
    date: Mapped[dt.date]
    name: Mapped[str | None] = mapped_column(String(300))
    # Plaid: buy, sell, cancel, cash, fee, transfer.
    type: Mapped[str] = mapped_column(String(16))
    subtype: Mapped[str | None] = mapped_column(String(40))
    quantity: Mapped[float | None] = mapped_column(Float)
    amount_cents: Mapped[int] = mapped_column(BigInteger)
    fees_cents: Mapped[int | None] = mapped_column(BigInteger)
    iso_currency: Mapped[str] = mapped_column(String(3), default="USD")


class SyncRun(TimestampMixin, Base):
    """Observability record for one sync of one Item."""

    __tablename__ = "sync_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id"), index=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    added: Mapped[int] = mapped_column(Integer, default=0)
    modified: Mapped[int] = mapped_column(Integer, default=0)
    removed: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(String(100))


class SetupState(TimestampMixin, Base):
    """Setup facts only ``sync`` can know, for the dashboard and Claude (Phase 6a, chunk 46).

    ``sync`` holds the secret store; ``api`` and ``mcp_server`` must never open
    it. So ``sync`` writes yes/no answers here (e.g. ``plaid_keys:production``:
    are Plaid keys stored for that environment?). Never a secret, a value or a
    hint of one.
    """

    __tablename__ = "setup_state"

    key: Mapped[str] = mapped_column(String(40), primary_key=True)
    done: Mapped[bool] = mapped_column(Boolean, default=False)
    checked_at: Mapped[datetime] = mapped_column(UTCDateTime)


ALERT_TYPES = ("reconcile_drift", "ledger_invariant")


class Alert(TimestampMixin, Base):
    """Something the owner should know about (CLAUDE.md §5). Dashboard-only, never sent out.

    ``key`` identifies what the alert is about (e.g. ``reconcile:3`` for account 3),
    so a check updates its one open alert instead of piling up new ones, and
    closes it (``dismissed_at``) when the problem goes away.
    """

    __tablename__ = "alerts"
    __table_args__ = (CheckConstraint(_in("type", ALERT_TYPES), name="type"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    type: Mapped[str] = mapped_column(String(40))
    key: Mapped[str] = mapped_column(String(100), index=True)
    payload_json: Mapped[str] = mapped_column(Text)
    dismissed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


AUDIT_OUTCOMES = ("ok", "error")


class AuditLog(TimestampMixin, Base):
    """One row per MCP tool call (CLAUDE.md §5, §7). Append-only.

    The MCP server writes it through a connection that may only INSERT into this
    table (``db.session.make_audit_engine``), and SQLite triggers refuse UPDATE
    and DELETE on it for everyone.
    """

    __tablename__ = "audit_log"
    __table_args__ = (CheckConstraint(_in("outcome", AUDIT_OUTCOMES), name="outcome"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    tool: Mapped[str] = mapped_column(String(64))
    args_json: Mapped[str] = mapped_column(Text)
    row_count: Mapped[int | None] = mapped_column(Integer)
    duration_ms: Mapped[int] = mapped_column(Integer)
    # "stdio" (Claude Desktop) or "http:<signed-in email>" (Cloudflare Access).
    caller: Mapped[str] = mapped_column(String(200))
    outcome: Mapped[str] = mapped_column(String(8))
    error: Mapped[str | None] = mapped_column(String(200))


FACT_TOPICS = ("income", "fixed_costs", "goals", "planned_expenses", "preferences")
FACT_STATUSES = ("pending", "active", "rejected", "superseded")
FACT_PROPOSERS = ("claude", "owner")
FACT_APPROVERS = ("owner", "claude")


class ProfileFact(TimestampMixin, Base):
    """A durable fact about the owner's finances (CLAUDE.md §8.4).

    Claude proposes facts (status ``pending``); nothing is used until it is
    approved (``active``), by the owner or by Claude when the owner asks in chat
    (``approved_by``). Approving a fact with the same topic and
    subject as an active one supersedes the old one; history is kept.
    Expiry is computed from ``expires_at`` (an active fact past it is expired).
    """

    __tablename__ = "profile_facts"
    __table_args__ = (
        CheckConstraint(_in("topic", FACT_TOPICS), name="topic"),
        CheckConstraint(_in("status", FACT_STATUSES), name="status"),
        CheckConstraint(_in("proposed_by", FACT_PROPOSERS), name="proposed_by"),
        CheckConstraint(_in("confidence", CONFIDENCES), name="confidence"),
        CheckConstraint(
            "approved_by IS NULL OR " + _in("approved_by", FACT_APPROVERS), name="approved_by"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    topic: Mapped[str] = mapped_column(String(20), index=True)
    # Short key ("rent", "paycheck", "safety_floor"): one active fact per topic+subject.
    subject: Mapped[str] = mapped_column(String(40))
    fact: Mapped[str] = mapped_column(Text)
    source_conversation: Mapped[str | None] = mapped_column(String(200))
    proposed_by: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(12), default="pending", index=True)
    confidence: Mapped[str] = mapped_column(String(10))
    event_date: Mapped[dt.date | None] = mapped_column()  # planned expenses: when
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    superseded_by: Mapped[int | None] = mapped_column(ForeignKey("profile_facts.id"))
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # Who approved it: the owner (CLI) or Claude (approve_fact/reword_fact, only when
    # the owner asks in chat). Shown everywhere so Claude's approvals can be undone.
    approved_by: Mapped[str | None] = mapped_column(String(10))


OBLIGATION_KINDS = ("card_statement", "rent", "tuition", "bill", "income")
OBLIGATION_SOURCES = ("plaid_liabilities", "recurring_detect", "profile", "manual")
OBLIGATION_STATUSES = ("active", "off", "stopped")
AMOUNT_BASES = ("owner", "current_balance", "highest_recent", "lowest_recent")


class Obligation(TimestampMixin, Base):
    """A committed future outflow or expected income (CLAUDE.md §6.4).

    ``amount_cents`` follows the ledger sign: positive = money out (bills, card
    payments), negative = money in (income). The schedule is ``due_date`` (one
    time) or ``rrule``, a small RRULE subset (``db.schedule``), counted from
    ``last_seen`` (the last time it actually happened).

    Detected rows (``source = recurring_detect``) are refreshed after every
    sync, keyed by ``detect_key``. ``status``: ``active``; ``off`` = the owner
    turned it off (detection never turns it back on); ``stopped`` = no longer
    seen in the data. ``amount_basis = owner`` / ``schedule_by_owner`` mean the
    owner set those, and detection leaves them alone.

    ``merchant`` is third-party text (shown to Claude as untrusted); ``label``
    is the owner's own name for it.
    """

    __tablename__ = "obligations"
    __table_args__ = (
        CheckConstraint(_in("kind", OBLIGATION_KINDS), name="kind"),
        CheckConstraint(_in("source", OBLIGATION_SOURCES), name="source"),
        CheckConstraint(_in("status", OBLIGATION_STATUSES), name="status"),
        CheckConstraint(_in("amount_basis", AMOUNT_BASES), name="amount_basis"),
        CheckConstraint("rrule IS NOT NULL OR due_date IS NOT NULL", name="has_schedule"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    label: Mapped[str | None] = mapped_column(String(60))
    merchant: Mapped[str | None] = mapped_column(String(120))
    account_id: Mapped[int | None] = mapped_column(ForeignKey("accounts.id"))
    # Card statements: the bank account that usually pays the card.
    pay_from_account_id: Mapped[int | None] = mapped_column(ForeignKey("accounts.id"))
    amount_cents: Mapped[int] = mapped_column(BigInteger)
    amount_basis: Mapped[str] = mapped_column(String(16), default="owner")
    rrule: Mapped[str | None] = mapped_column(String(80))
    due_date: Mapped[dt.date | None] = mapped_column()
    last_seen: Mapped[dt.date | None] = mapped_column()
    source: Mapped[str] = mapped_column(String(20))
    detect_key: Mapped[str | None] = mapped_column(String(160), unique=True)
    status: Mapped[str] = mapped_column(String(10), default="active", index=True)
    schedule_by_owner: Mapped[bool] = mapped_column(Boolean, default=False)
    evidence_count: Mapped[int | None] = mapped_column(Integer)
    last_detected_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
