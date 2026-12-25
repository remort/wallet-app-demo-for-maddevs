"""initial tables

Revision ID: 9146283d37c1
Revises:
Create Date: 2026-04-09 18:11:36.803020+00:00

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '9146283d37c1'
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'payments',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('payment_id', sa.String(length=36), nullable=False),
        sa.Column('customer_id', sa.String(length=64), nullable=False),
        sa.Column('amount', sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('description', sa.String(length=255), nullable=False),
        sa.Column('idempotency_key', sa.String(length=255), nullable=False),
        sa.Column(
            'status',
            sa.Enum('PENDING', 'SUCCEEDED', 'FAILED', name='paymentstatus'),
            nullable=False,
        ),
        sa.Column('stripe_payment_intent_id', sa.String(length=255), nullable=True),
        sa.Column('stripe_client_secret', sa.String(length=500), nullable=True),
        sa.Column('failure_code', sa.String(length=100), nullable=True),
        sa.Column('failure_message', sa.String(length=500), nullable=True),
        sa.Column(
            'created_at',
            sa.DateTime(),
            server_default=sa.text('CURRENT_TIMESTAMP'),
            nullable=False,
        ),
        sa.Column('processed_at', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint(
            'customer_id',
            'idempotency_key',
            name='uq_payments_customer_idempotency',
        ),
        sa.UniqueConstraint(
            'stripe_payment_intent_id',
            name='uq_payments_stripe_payment_intent_id',
        ),
    )
    op.create_index(
        op.f('ix_payments_payment_id'),
        'payments',
        ['payment_id'],
        unique=True,
    )
    op.create_index(
        op.f('ix_payments_customer_id'),
        'payments',
        ['customer_id'],
        unique=False,
    )

    op.create_table(
        'wallets',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('customer_id', sa.String(length=64), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column(
            'balance',
            sa.Numeric(precision=14, scale=2),
            server_default=sa.text('0'),
            nullable=False,
        ),
        sa.Column(
            'created_at',
            sa.DateTime(),
            server_default=sa.text('CURRENT_TIMESTAMP'),
            nullable=False,
        ),
        sa.Column(
            'updated_at',
            sa.DateTime(),
            server_default=sa.text('CURRENT_TIMESTAMP'),
            nullable=False,
        ),
        sa.CheckConstraint('balance >= 0', name='ck_wallets_balance_nonnegative'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint(
            'customer_id',
            'currency',
            name='uq_wallets_customer_currency',
        ),
    )
    op.create_index(
        op.f('ix_wallets_customer_id'), 'wallets', ['customer_id'], unique=False
    )

    op.create_table(
        'wallet_transactions',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('wallet_id', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(length=32), nullable=False),
        sa.Column('amount', sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column('balance_after', sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column('reference_id', sa.String(length=36), nullable=False),
        sa.Column('description', sa.String(length=255), nullable=True),
        sa.Column(
            'created_at',
            sa.DateTime(),
            server_default=sa.text('CURRENT_TIMESTAMP'),
            nullable=False,
        ),
        sa.CheckConstraint(
            'amount <> 0', name='ck_wallet_transactions_amount_nonzero'
        ),
        sa.ForeignKeyConstraint(['wallet_id'], ['wallets.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint(
            'wallet_id',
            'kind',
            'reference_id',
            name='uq_wallet_transactions_wallet_kind_ref',
        ),
    )
    op.create_index(
        op.f('ix_wallet_transactions_wallet_id'),
        'wallet_transactions',
        ['wallet_id'],
        unique=False,
    )
    op.create_index(
        'ix_wallet_transactions_wallet_id_id',
        'wallet_transactions',
        ['wallet_id', 'id'],
        unique=False,
    )

    op.create_table(
        'orders',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('order_id', sa.String(length=36), nullable=False),
        sa.Column('customer_id', sa.String(length=64), nullable=False),
        sa.Column('amount', sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('description', sa.String(length=255), nullable=True),
        sa.Column('status', sa.String(length=32), nullable=False),
        sa.Column(
            'created_at',
            sa.DateTime(),
            server_default=sa.text('CURRENT_TIMESTAMP'),
            nullable=False,
        ),
        sa.Column('paid_at', sa.DateTime(), nullable=True),
        sa.Column('cancelled_at', sa.DateTime(), nullable=True),
        sa.Column('delivered_at', sa.DateTime(), nullable=True),
        sa.CheckConstraint('amount > 0', name='ck_orders_amount_positive'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        op.f('ix_orders_order_id'), 'orders', ['order_id'], unique=True
    )
    op.create_index(
        op.f('ix_orders_customer_id'), 'orders', ['customer_id'], unique=False
    )

    op.create_table(
        'stripe_webhook_events',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('event_id', sa.String(length=255), nullable=False),
        sa.Column('event_type', sa.String(length=100), nullable=False),
        sa.Column('payment_id', sa.String(length=36), nullable=True),
        sa.Column('payload', sa.JSON(), nullable=False),
        sa.Column(
            'processed_at',
            sa.DateTime(),
            server_default=sa.text('CURRENT_TIMESTAMP'),
            nullable=False,
        ),
        sa.Column(
            'created_at',
            sa.DateTime(),
            server_default=sa.text('CURRENT_TIMESTAMP'),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('event_id'),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('stripe_webhook_events')

    op.drop_index(op.f('ix_orders_customer_id'), table_name='orders')
    op.drop_index(op.f('ix_orders_order_id'), table_name='orders')
    op.drop_table('orders')

    op.drop_index(
        'ix_wallet_transactions_wallet_id_id', table_name='wallet_transactions'
    )
    op.drop_index(
        op.f('ix_wallet_transactions_wallet_id'), table_name='wallet_transactions'
    )
    op.drop_table('wallet_transactions')

    op.drop_index(op.f('ix_wallets_customer_id'), table_name='wallets')
    op.drop_table('wallets')

    op.drop_index(op.f('ix_payments_customer_id'), table_name='payments')
    op.drop_index(op.f('ix_payments_payment_id'), table_name='payments')
    op.drop_table('payments')
    op.execute('DROP TYPE IF EXISTS paymentstatus')
