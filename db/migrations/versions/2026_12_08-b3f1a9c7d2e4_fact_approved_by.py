"""profile_facts.approved_by: who approved a fact (owner or Claude)

Claude may approve and reword facts when the
owner asks in chat. Facts it approves are marked so they can be spotted and
undone. Every fact approved before this change was approved by the owner.

Revision ID: b3f1a9c7d2e4
Revises: 8874f12a7a41
Create Date: 2026-12-08 10:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b3f1a9c7d2e4"  # pragma: allowlist secret (Alembic revision id)
down_revision: str | Sequence[str] | None = "8874f12a7a41"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("profile_facts", schema=None) as batch_op:
        batch_op.add_column(sa.Column("approved_by", sa.String(length=10), nullable=True))
        batch_op.create_check_constraint(
            "approved_by", "approved_by IS NULL OR approved_by IN ('owner', 'claude')"
        )
    op.execute(
        "UPDATE profile_facts SET approved_by = 'owner' "
        "WHERE status IN ('active', 'superseded')"
    )


def downgrade() -> None:
    with op.batch_alter_table("profile_facts", schema=None) as batch_op:
        batch_op.drop_constraint(op.f("ck_profile_facts_approved_by"), type_="check")
        batch_op.drop_column("approved_by")
