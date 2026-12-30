"""events and ticketing

Revision ID: 9c1f0a7d52be
Revises: 686796f35aed
Create Date: 2026-12-30 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '9c1f0a7d52be'
down_revision: Union[str, None] = '686796f35aed'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'events',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('organiser_name', sa.String(length=255), nullable=False),
        sa.Column('title', sa.String(length=255), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('venue', sa.String(length=255), nullable=False),
        sa.Column('starts_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('ends_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('capacity', sa.Integer(), nullable=True),
        sa.Column('status', sa.String(length=20), nullable=False),
        sa.Column('share_token', sa.String(length=32), nullable=False),
        sa.Column('created_by', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('capacity IS NULL OR capacity > 0', name='ck_events_capacity_positive'),
    )
    op.create_index('ix_events_created_by', 'events', ['created_by'])
    op.create_index('ix_events_share_token', 'events', ['share_token'], unique=True)

    op.create_table(
        'ticket_types',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('event_id', sa.Integer(), sa.ForeignKey('events.id'), nullable=False),
        sa.Column('name', sa.String(length=120), nullable=False),
        sa.Column('price', sa.Numeric(12, 2), nullable=False),
        sa.Column('quantity', sa.Integer(), nullable=False),
        sa.CheckConstraint('price >= 0', name='ck_ticket_types_price_positive'),
        sa.CheckConstraint('quantity > 0', name='ck_ticket_types_quantity_positive'),
    )
    op.create_index('ix_ticket_types_event_id', 'ticket_types', ['event_id'])

    op.create_table(
        'ticket_orders',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('event_id', sa.Integer(), sa.ForeignKey('events.id'), nullable=False),
        sa.Column('ticket_type_id', sa.Integer(), sa.ForeignKey('ticket_types.id'), nullable=False),
        sa.Column('order_token', sa.String(length=48), nullable=False),
        sa.Column('buyer_name', sa.String(length=255), nullable=False),
        sa.Column('buyer_email', sa.String(length=255), nullable=False),
        sa.Column('buyer_phone', sa.String(length=32), nullable=True),
        sa.Column('quantity', sa.Integer(), nullable=False),
        sa.Column('amount', sa.Numeric(12, 2), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False),
        sa.Column('hold_expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('confirmed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('quantity > 0', name='ck_ticket_orders_quantity_positive'),
        sa.CheckConstraint('amount >= 0', name='ck_ticket_orders_amount_positive'),
    )
    op.create_index('ix_ticket_orders_event_status', 'ticket_orders', ['event_id', 'status'])
    op.create_index('ix_ticket_orders_ticket_type_id', 'ticket_orders', ['ticket_type_id'])
    op.create_index('ix_ticket_orders_order_token', 'ticket_orders', ['order_token'], unique=True)

    op.create_table(
        'tickets',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('event_id', sa.Integer(), sa.ForeignKey('events.id'), nullable=False),
        sa.Column('order_id', sa.Integer(), sa.ForeignKey('ticket_orders.id'), nullable=False),
        sa.Column('code', sa.String(length=16), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False),
        sa.Column('checked_in_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('checked_in_by', sa.Integer(), sa.ForeignKey('users.id'), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index('ix_tickets_event_id', 'tickets', ['event_id'])
    op.create_index('ix_tickets_order_id', 'tickets', ['order_id'])
    op.create_index('ix_tickets_code', 'tickets', ['code'], unique=True)

    op.create_table(
        'event_payouts',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('event_id', sa.Integer(), sa.ForeignKey('events.id'), nullable=False),
        sa.Column('title', sa.String(length=255), nullable=False),
        sa.Column('amount', sa.Numeric(12, 2), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False),
        sa.Column('outcome_unknown', sa.Boolean(), nullable=False),
        sa.Column('destination_bank_name', sa.String(length=128), nullable=False),
        sa.Column('destination_bank_code', sa.String(length=16), nullable=False),
        sa.Column('destination_account_number', sa.String(length=32), nullable=False),
        sa.Column('destination_account_name', sa.String(length=255), nullable=False),
        sa.Column('payout_reference', sa.String(length=64), nullable=True),
        sa.Column('payout_error', sa.Text(), nullable=True),
        sa.Column('raw_payout_payload', sa.JSON(), nullable=True),
        sa.Column('requested_by', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('paid_out_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('paid_out_by', sa.Integer(), sa.ForeignKey('users.id'), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('amount > 0', name='ck_event_payouts_amount_positive'),
    )
    op.create_index('ix_event_payouts_event_id', 'event_payouts', ['event_id'])
    op.create_index(
        'ix_event_payouts_payout_reference', 'event_payouts', ['payout_reference'], unique=True
    )

    # Events are audited too, and they have no community.
    with op.batch_alter_table('audit_logs') as batch_op:
        batch_op.alter_column('community_id', existing_type=sa.Integer(), nullable=True)

    with op.batch_alter_table('payments') as batch_op:
        batch_op.alter_column('collection_id', existing_type=sa.Integer(), nullable=True)
        batch_op.add_column(sa.Column('ticket_order_id', sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            'payments_ticket_order_id_fkey', 'ticket_orders', ['ticket_order_id'], ['id']
        )
        batch_op.create_index('ix_payments_ticket_order_id', ['ticket_order_id'], unique=True)
        batch_op.create_check_constraint(
            'ck_payments_one_source',
            '(collection_id IS NULL) <> (ticket_order_id IS NULL)',
        )


def downgrade() -> None:
    # Refuses to run (NOT NULL violation) while ticket payments or event audit
    # rows exist, rather than deleting records to make the old schema fit.
    with op.batch_alter_table('audit_logs') as batch_op:
        batch_op.alter_column('community_id', existing_type=sa.Integer(), nullable=False)
    with op.batch_alter_table('payments') as batch_op:
        batch_op.alter_column('collection_id', existing_type=sa.Integer(), nullable=False)
        batch_op.drop_constraint('ck_payments_one_source', type_='check')
        batch_op.drop_index('ix_payments_ticket_order_id')
        batch_op.drop_constraint('payments_ticket_order_id_fkey', type_='foreignkey')
        batch_op.drop_column('ticket_order_id')
    op.drop_table('event_payouts')
    op.drop_table('tickets')
    op.drop_table('ticket_orders')
    op.drop_table('ticket_types')
    op.drop_table('events')
