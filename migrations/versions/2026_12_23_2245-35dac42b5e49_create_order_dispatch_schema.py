"""create order dispatch schema

Revision ID: 35dac42b5e49
Revises: 
Create Date: 2026-12-23 22:45:54.126639+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# Identifiers used by Alembic to order migrations.
revision: str = '35dac42b5e49'
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Applies this schema change.
def upgrade() -> None:
    """Move the schema forward to this revision."""
    op.create_table('restaurants',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('address', sa.String(length=500), nullable=False),
    sa.Column('latitude', sa.Double(), nullable=False),
    sa.Column('longitude', sa.Double(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('latitude BETWEEN -90 AND 90', name=op.f('ck_restaurants_latitude_range')),
    sa.CheckConstraint('longitude BETWEEN -180 AND 180', name=op.f('ck_restaurants_longitude_range')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_restaurants'))
    )
    op.create_table('riders',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('availability_status', sa.Enum('OFFLINE', 'AVAILABLE', 'BUSY', name='availability_status', native_enum=False, create_constraint=True, length=32), server_default='OFFLINE', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_riders'))
    )
    op.create_table('orders',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('restaurant_id', sa.Uuid(), nullable=False),
    sa.Column('rider_id', sa.Uuid(), nullable=True),
    sa.Column('customer_id', sa.String(length=64), nullable=False),
    sa.Column('delivery_address', sa.String(length=500), nullable=False),
    sa.Column('delivery_latitude', sa.Double(), nullable=False),
    sa.Column('delivery_longitude', sa.Double(), nullable=False),
    sa.Column('current_status', sa.Enum('CREATED', 'SEARCHING_RIDER', 'RIDER_ASSIGNED', 'PICKED_UP', 'DELIVERED', 'CANCELLED', 'DISPATCH_FAILED', name='current_status', native_enum=False, create_constraint=True, length=32), server_default='CREATED', nullable=False),
    sa.Column('idempotency_key', sa.String(length=255), nullable=False),
    sa.Column('request_fingerprint', sa.String(length=64), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("current_status NOT IN ('RIDER_ASSIGNED', 'PICKED_UP', 'DELIVERED') OR rider_id IS NOT NULL", name=op.f('ck_orders_rider_present_when_assigned')),
    sa.CheckConstraint("request_fingerprint ~ '^[0-9a-f]{64}$'", name=op.f('ck_orders_request_fingerprint_sha256')),
    sa.CheckConstraint('delivery_latitude BETWEEN -90 AND 90', name=op.f('ck_orders_delivery_latitude_range')),
    sa.CheckConstraint('delivery_longitude BETWEEN -180 AND 180', name=op.f('ck_orders_delivery_longitude_range')),
    sa.ForeignKeyConstraint(['restaurant_id'], ['restaurants.id'], name=op.f('fk_orders_restaurant_id_restaurants'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['rider_id'], ['riders.id'], name=op.f('fk_orders_rider_id_riders'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_orders')),
    sa.UniqueConstraint('customer_id', 'idempotency_key', name='uq_orders_customer_id_idempotency_key')
    )
    op.create_index('ix_orders_current_status_created_at', 'orders', ['current_status', 'created_at'], unique=False)
    op.create_index('ix_orders_rider_id_created_at', 'orders', ['rider_id', 'created_at'], unique=False)
    op.create_index('uq_orders_rider_id_active', 'orders', ['rider_id'], unique=True, postgresql_where=sa.text("current_status IN ('RIDER_ASSIGNED', 'PICKED_UP')"))
    op.create_table('order_status_history',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('order_id', sa.Uuid(), nullable=False),
    sa.Column('previous_status', sa.Enum('CREATED', 'SEARCHING_RIDER', 'RIDER_ASSIGNED', 'PICKED_UP', 'DELIVERED', 'CANCELLED', 'DISPATCH_FAILED', name='previous_status', native_enum=False, create_constraint=True, length=32), nullable=True),
    sa.Column('new_status', sa.Enum('CREATED', 'SEARCHING_RIDER', 'RIDER_ASSIGNED', 'PICKED_UP', 'DELIVERED', 'CANCELLED', 'DISPATCH_FAILED', name='new_status', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('changed_at', sa.DateTime(timezone=True), server_default=sa.text('clock_timestamp()'), nullable=False),
    sa.CheckConstraint('previous_status IS DISTINCT FROM new_status', name=op.f('ck_order_status_history_status_changed')),
    sa.ForeignKeyConstraint(['order_id'], ['orders.id'], name=op.f('fk_order_status_history_order_id_orders'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_order_status_history'))
    )
    op.create_index('ix_order_status_history_order_id_changed_at', 'order_status_history', ['order_id', 'changed_at'], unique=False)
    op.create_table('outbox_events',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('order_id', sa.Uuid(), nullable=False),
    sa.Column('event_type', sa.String(length=100), nullable=False),
    sa.Column('payload', postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('published_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('attempt_count', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.CheckConstraint('attempt_count >= 0', name=op.f('ck_outbox_events_attempt_count_not_negative')),
    sa.ForeignKeyConstraint(['order_id'], ['orders.id'], name=op.f('fk_outbox_events_order_id_orders'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_outbox_events'))
    )
    op.create_index('ix_outbox_events_created_at_unpublished', 'outbox_events', ['created_at'], unique=False, postgresql_where=sa.text('published_at IS NULL'))
    op.create_table('rider_offers',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('order_id', sa.Uuid(), nullable=False),
    sa.Column('rider_id', sa.Uuid(), nullable=False),
    sa.Column('status', sa.Enum('PENDING', 'ACCEPTED', 'REJECTED', 'EXPIRED', 'CANCELLED', name='status', native_enum=False, create_constraint=True, length=32), server_default='PENDING', nullable=False),
    sa.Column('offered_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('responded_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("(status IN ('ACCEPTED', 'REJECTED')) = (responded_at IS NOT NULL)", name=op.f('ck_rider_offers_responded_at_matches_status')),
    sa.CheckConstraint('expires_at > offered_at', name=op.f('ck_rider_offers_expires_after_offered')),
    sa.ForeignKeyConstraint(['order_id'], ['orders.id'], name=op.f('fk_rider_offers_order_id_orders'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['rider_id'], ['riders.id'], name=op.f('fk_rider_offers_rider_id_riders'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_rider_offers'))
    )
    op.create_index('ix_rider_offers_expires_at_pending', 'rider_offers', ['expires_at'], unique=False, postgresql_where=sa.text("status = 'PENDING'"))
    op.create_index('ix_rider_offers_order_id', 'rider_offers', ['order_id'], unique=False)
    op.create_index('ix_rider_offers_rider_id_expires_at_pending', 'rider_offers', ['rider_id', 'expires_at'], unique=False, postgresql_where=sa.text("status = 'PENDING'"))
    op.create_index('uq_rider_offers_order_id_accepted', 'rider_offers', ['order_id'], unique=True, postgresql_where=sa.text("status = 'ACCEPTED'"))
    op.create_index('uq_rider_offers_order_id_rider_id_pending', 'rider_offers', ['order_id', 'rider_id'], unique=True, postgresql_where=sa.text("status = 'PENDING'"))


# Reverses this schema change.
def downgrade() -> None:
    """Return the schema to the previous revision."""
    op.drop_index('uq_rider_offers_order_id_rider_id_pending', table_name='rider_offers', postgresql_where=sa.text("status = 'PENDING'"))
    op.drop_index('uq_rider_offers_order_id_accepted', table_name='rider_offers', postgresql_where=sa.text("status = 'ACCEPTED'"))
    op.drop_index('ix_rider_offers_rider_id_expires_at_pending', table_name='rider_offers', postgresql_where=sa.text("status = 'PENDING'"))
    op.drop_index('ix_rider_offers_order_id', table_name='rider_offers')
    op.drop_index('ix_rider_offers_expires_at_pending', table_name='rider_offers', postgresql_where=sa.text("status = 'PENDING'"))
    op.drop_table('rider_offers')
    op.drop_index('ix_outbox_events_created_at_unpublished', table_name='outbox_events', postgresql_where=sa.text('published_at IS NULL'))
    op.drop_table('outbox_events')
    op.drop_index('ix_order_status_history_order_id_changed_at', table_name='order_status_history')
    op.drop_table('order_status_history')
    op.drop_index('uq_orders_rider_id_active', table_name='orders', postgresql_where=sa.text("current_status IN ('RIDER_ASSIGNED', 'PICKED_UP')"))
    op.drop_index('ix_orders_rider_id_created_at', table_name='orders')
    op.drop_index('ix_orders_current_status_created_at', table_name='orders')
    op.drop_table('orders')
    op.drop_table('riders')
    op.drop_table('restaurants')
