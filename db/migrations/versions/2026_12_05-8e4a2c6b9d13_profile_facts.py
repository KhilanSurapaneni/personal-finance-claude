"""profile facts

Revision ID: 8e4a2c6b9d13
Revises: 6c2e8a4d1f07
Create Date: 2026-12-05 15:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "8e4a2c6b9d13"  # pragma: allowlist secret (Alembic revision id)
down_revision: str | Sequence[str] | None = "6c2e8a4d1f07"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "profile_facts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("topic", sa.String(length=20), nullable=False),
        sa.Column("subject", sa.String(length=40), nullable=False),
        sa.Column("fact", sa.Text(), nullable=False),
        sa.Column("source_conversation", sa.String(length=200), nullable=True),
        sa.Column("proposed_by", sa.String(length=10), nullable=False),
        sa.Column("status", sa.String(length=12), nullable=False),
        sa.Column("confidence", sa.String(length=10), nullable=False),
        sa.Column("event_date", sa.Date(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("superseded_by", sa.Integer(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "confidence IN ('high', 'medium', 'low')", name=op.f("ck_profile_facts_confidence")
        ),
        sa.CheckConstraint(
            "proposed_by IN ('claude', 'owner')", name=op.f("ck_profile_facts_proposed_by")
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'active', 'rejected', 'superseded')",
            name=op.f("ck_profile_facts_status"),
        ),
        sa.CheckConstraint(
            "topic IN ('income', 'fixed_costs', 'goals', 'planned_expenses', 'preferences')",
            name=op.f("ck_profile_facts_topic"),
        ),
        sa.ForeignKeyConstraint(
            ["superseded_by"],
            ["profile_facts.id"],
            name=op.f("fk_profile_facts_superseded_by_profile_facts"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_profile_facts")),
    )
    op.create_index(op.f("ix_profile_facts_status"), "profile_facts", ["status"])
    op.create_index(op.f("ix_profile_facts_topic"), "profile_facts", ["topic"])


def downgrade() -> None:
    op.drop_index(op.f("ix_profile_facts_topic"), table_name="profile_facts")
    op.drop_index(op.f("ix_profile_facts_status"), table_name="profile_facts")
    op.drop_table("profile_facts")
