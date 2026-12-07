"""obligations

Revision ID: 4d9b2e7a1c30
Revises: 8e4a2c6b9d13
Create Date: 2026-12-06 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "4d9b2e7a1c30"  # pragma: allowlist secret (Alembic revision id)
down_revision: str | Sequence[str] | None = "8e4a2c6b9d13"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "obligations",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("label", sa.String(length=60), nullable=True),
        sa.Column("merchant", sa.String(length=120), nullable=True),
        sa.Column("account_id", sa.Integer(), nullable=True),
        sa.Column("pay_from_account_id", sa.Integer(), nullable=True),
        sa.Column("amount_cents", sa.BigInteger(), nullable=False),
        sa.Column("amount_basis", sa.String(length=16), nullable=False),
        sa.Column("rrule", sa.String(length=80), nullable=True),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("last_seen", sa.Date(), nullable=True),
        sa.Column("source", sa.String(length=20), nullable=False),
        sa.Column("detect_key", sa.String(length=160), nullable=True),
        sa.Column("status", sa.String(length=10), nullable=False),
        sa.Column("schedule_by_owner", sa.Boolean(), nullable=False),
        sa.Column("evidence_count", sa.Integer(), nullable=True),
        sa.Column("last_detected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "amount_basis IN ('owner', 'current_balance', 'highest_recent', 'lowest_recent')",
            name=op.f("ck_obligations_amount_basis"),
        ),
        sa.CheckConstraint(
            "kind IN ('card_statement', 'rent', 'tuition', 'bill', 'income')",
            name=op.f("ck_obligations_kind"),
        ),
        sa.CheckConstraint(
            "source IN ('plaid_liabilities', 'recurring_detect', 'profile', 'manual')",
            name=op.f("ck_obligations_source"),
        ),
        sa.CheckConstraint(
            "status IN ('active', 'off', 'stopped')", name=op.f("ck_obligations_status")
        ),
        sa.CheckConstraint(
            "rrule IS NOT NULL OR due_date IS NOT NULL", name=op.f("ck_obligations_has_schedule")
        ),
        sa.ForeignKeyConstraint(
            ["account_id"], ["accounts.id"], name=op.f("fk_obligations_account_id_accounts")
        ),
        sa.ForeignKeyConstraint(
            ["pay_from_account_id"],
            ["accounts.id"],
            name=op.f("fk_obligations_pay_from_account_id_accounts"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_obligations")),
        sa.UniqueConstraint("detect_key", name=op.f("uq_obligations_detect_key")),
    )
    op.create_index(op.f("ix_obligations_status"), "obligations", ["status"])


def downgrade() -> None:
    op.drop_index(op.f("ix_obligations_status"), table_name="obligations")
    op.drop_table("obligations")
