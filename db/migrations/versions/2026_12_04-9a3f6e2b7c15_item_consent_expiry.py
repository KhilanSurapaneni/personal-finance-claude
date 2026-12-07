"""item consent expiry

Revision ID: 9a3f6e2b7c15
Revises: 5e8b1c0d4f21
Create Date: 2026-12-04 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "9a3f6e2b7c15"  # pragma: allowlist secret (Alembic revision id)
down_revision: str | Sequence[str] | None = "5e8b1c0d4f21"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Nullable column: a plain ADD COLUMN, no table rebuild."""
    op.add_column("items", sa.Column("consent_expires_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    with op.batch_alter_table("items", schema=None) as batch_op:
        batch_op.drop_column("consent_expires_at")
