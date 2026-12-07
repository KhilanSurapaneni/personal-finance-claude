"""Transfer decisions: decided links, exclusions, rules re-run requests

Phase 5: the owner can confirm a transfer, say a
transaction is not a transfer, or pair two sides themselves, in the CLI, the
dashboard or by asking Claude. Decisions are rows the matcher reads; Claude
and the dashboard ask the sync daemon to re-run the rules.

Revision ID: c7e2a4d9f1b6
Revises: b3f1a9c7d2e4
Create Date: 2026-12-09 10:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c7e2a4d9f1b6"  # pragma: allowlist secret (Alembic revision id)
down_revision: str | Sequence[str] | None = "b3f1a9c7d2e4"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DECIDERS = "('owner', 'claude')"


def upgrade() -> None:
    with op.batch_alter_table("transfer_links", schema=None) as batch_op:
        batch_op.add_column(sa.Column("decided_by", sa.String(length=10), nullable=True))
        batch_op.add_column(sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.create_check_constraint(
            "decided_by", f"decided_by IS NULL OR decided_by IN {DECIDERS}"
        )
    # Links the owner made before this change (rule 'manual') were their decision.
    op.execute("UPDATE transfer_links SET decided_by = 'owner' WHERE rule = 'manual'")

    op.create_table(
        "transfer_exclusions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("txn_id", sa.Integer(), nullable=False),
        sa.Column("decided_by", sa.String(length=10), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(f"decided_by IN {DECIDERS}", name=op.f("ck_transfer_exclusions_decided_by")),
        sa.ForeignKeyConstraint(
            ["txn_id"], ["transactions.id"], name=op.f("fk_transfer_exclusions_txn_id_transactions")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_transfer_exclusions")),
        sa.UniqueConstraint("txn_id", name=op.f("uq_transfer_exclusions_txn_id")),
    )
    op.create_table(
        "rules_requests",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("requested_by", sa.String(length=10), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("done_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            f"requested_by IN {DECIDERS}", name=op.f("ck_rules_requests_requested_by")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rules_requests")),
    )
    op.create_index(op.f("ix_rules_requests_done_at"), "rules_requests", ["done_at"])


def downgrade() -> None:
    op.drop_index(op.f("ix_rules_requests_done_at"), table_name="rules_requests")
    op.drop_table("rules_requests")
    op.drop_table("transfer_exclusions")
    with op.batch_alter_table("transfer_links", schema=None) as batch_op:
        batch_op.drop_constraint(op.f("ck_transfer_links_decided_by"), type_="check")
        batch_op.drop_column("decided_at")
        batch_op.drop_column("decided_by")
