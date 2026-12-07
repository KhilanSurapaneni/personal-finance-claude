"""item source (plaid or csv)

Revision ID: 5e8b1c0d4f21
Revises: 7c1d4e2a9b30
Create Date: 2026-12-04 09:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "5e8b1c0d4f21"  # pragma: allowlist secret (Alembic revision id)
down_revision: str | Sequence[str] | None = "7c1d4e2a9b30"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Every existing Item came from Plaid.

    Added in place (no table rebuild): rebuilding ``items`` on SQLite fails once
    accounts reference it. SQLite accepts a named CHECK on ADD COLUMN.
    """
    if op.get_bind().dialect.name == "sqlite":
        op.execute(
            "ALTER TABLE items ADD COLUMN source VARCHAR(10) NOT NULL DEFAULT 'plaid' "
            "CONSTRAINT ck_items_source CHECK (source IN ('plaid', 'csv'))"
        )
        return
    op.add_column(
        "items", sa.Column("source", sa.String(length=10), nullable=False, server_default="plaid")
    )
    op.create_check_constraint("source", "items", "source IN ('plaid', 'csv')")


def downgrade() -> None:
    with op.batch_alter_table("items", schema=None) as batch_op:
        batch_op.drop_constraint(op.f("ck_items_source"), type_="check")
        batch_op.drop_column("source")
