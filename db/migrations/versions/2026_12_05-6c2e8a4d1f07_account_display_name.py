"""account display name

Revision ID: 6c2e8a4d1f07
Revises: 3b7d9f1a2c48
Create Date: 2026-12-05 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "6c2e8a4d1f07"  # pragma: allowlist secret (Alembic revision id)
down_revision: str | Sequence[str] | None = "3b7d9f1a2c48"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Nullable column: a plain ADD COLUMN, no table rebuild."""
    op.add_column("accounts", sa.Column("display_name", sa.String(length=60), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("accounts", schema=None) as batch_op:
        batch_op.drop_column("display_name")
