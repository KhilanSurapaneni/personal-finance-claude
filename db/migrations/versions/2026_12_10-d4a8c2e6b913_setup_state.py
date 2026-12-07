"""Setup state: what sync knows about setup, for the dashboard and Claude

Phase 6a, chunk 46: first-run screens show the next setup step. Whether Plaid
keys are stored is known only to sync (the secret store), so sync records a
yes/no per environment here.

Revision ID: d4a8c2e6b913
Revises: c7e2a4d9f1b6
Create Date: 2026-12-10 10:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d4a8c2e6b913"  # pragma: allowlist secret (Alembic revision id)
down_revision: str | Sequence[str] | None = "c7e2a4d9f1b6"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "setup_state",
        sa.Column("key", sa.String(length=40), nullable=False),
        sa.Column("done", sa.Boolean(), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_setup_state")),
    )


def downgrade() -> None:
    op.drop_table("setup_state")
