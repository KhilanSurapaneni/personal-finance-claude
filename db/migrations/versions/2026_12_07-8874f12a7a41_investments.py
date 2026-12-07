"""investments

Revision ID: 8874f12a7a41
Revises: 4d9b2e7a1c30
Create Date: 2026-12-07 10:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "8874f12a7a41"  # pragma: allowlist secret (Alembic revision id)
down_revision: str | Sequence[str] | None = "4d9b2e7a1c30"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('securities',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('plaid_security_id', sa.String(length=64), nullable=False),
    sa.Column('ticker', sa.String(length=16), nullable=True),
    sa.Column('name', sa.String(length=200), nullable=True),
    sa.Column('type', sa.String(length=32), nullable=True),
    sa.Column('is_cash_equivalent', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_securities')),
    sa.UniqueConstraint('plaid_security_id', name=op.f('uq_securities_plaid_security_id'))
    )
    op.create_table('holdings',
    sa.Column('account_id', sa.Integer(), nullable=False),
    sa.Column('security_id', sa.Integer(), nullable=False),
    sa.Column('date', sa.Date(), nullable=False),
    sa.Column('quantity', sa.Float(), nullable=False),
    sa.Column('value_cents', sa.BigInteger(), nullable=False),
    sa.Column('cost_basis_cents', sa.BigInteger(), nullable=True),
    sa.Column('iso_currency', sa.String(length=3), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['account_id'], ['accounts.id'], name=op.f('fk_holdings_account_id_accounts')),
    sa.ForeignKeyConstraint(['security_id'], ['securities.id'], name=op.f('fk_holdings_security_id_securities')),
    sa.PrimaryKeyConstraint('account_id', 'security_id', 'date', name=op.f('pk_holdings'))
    )
    op.create_table('investment_txns',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('account_id', sa.Integer(), nullable=False),
    sa.Column('security_id', sa.Integer(), nullable=True),
    sa.Column('plaid_investment_transaction_id', sa.String(length=64), nullable=False),
    sa.Column('date', sa.Date(), nullable=False),
    sa.Column('name', sa.String(length=300), nullable=True),
    sa.Column('type', sa.String(length=16), nullable=False),
    sa.Column('subtype', sa.String(length=40), nullable=True),
    sa.Column('quantity', sa.Float(), nullable=True),
    sa.Column('amount_cents', sa.BigInteger(), nullable=False),
    sa.Column('fees_cents', sa.BigInteger(), nullable=True),
    sa.Column('iso_currency', sa.String(length=3), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['account_id'], ['accounts.id'], name=op.f('fk_investment_txns_account_id_accounts')),
    sa.ForeignKeyConstraint(['security_id'], ['securities.id'], name=op.f('fk_investment_txns_security_id_securities')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_investment_txns')),
    sa.UniqueConstraint('plaid_investment_transaction_id', name=op.f('uq_investment_txns_plaid_investment_transaction_id'))
    )
    with op.batch_alter_table('investment_txns', schema=None) as batch_op:
        batch_op.create_index('ix_investment_txns_account_date', ['account_id', 'date'], unique=False)



def downgrade() -> None:
    with op.batch_alter_table('investment_txns', schema=None) as batch_op:
        batch_op.drop_index('ix_investment_txns_account_date')

    op.drop_table('investment_txns')
    op.drop_table('holdings')
    op.drop_table('securities')
