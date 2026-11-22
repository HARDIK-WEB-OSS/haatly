from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    PrimaryKeyConstraint,
    Table,
    Text,
    UniqueConstraint,
    column,
    table,
)
from sqlalchemy.dialects.postgresql import UUID

from haatly.catalog.public import catalog_metadata
from haatly.identity.public import identity_metadata
from haatly.inventory.public import inventory_metadata
from haatly.platform.public import module_metadata
from haatly.stores.public import stores_metadata

SCHEMA = "ordering"
metadata = module_metadata(SCHEMA)
stores = stores_metadata.tables["stores.stores"]
users = identity_metadata.tables["identity.users"]
variants = catalog_metadata.tables["catalog.variants"]
movements = inventory_metadata.tables["inventory.movements"]
STATUSES = (
    "('pending_payment', 'paid', 'expired', 'cancelled', 'refund_pending', 'refunded', "
    "'shipped', 'delivered', 'return_requested', 'completed')"
)


def stamp(name: str, *, nullable: bool = False) -> Column[datetime]:
    return Column(name, DateTime(timezone=True), nullable=nullable)


orders = Table(
    "orders",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("store_id", UUID(as_uuid=True), nullable=False),
    Column("buyer_user_id", UUID(as_uuid=True), nullable=False),
    Column("placed_by_role", Text, nullable=False),
    Column("placed_by_store_id", UUID(as_uuid=True), nullable=True),
    Column("status", Text, nullable=False),
    Column("total_paise", BigInteger, nullable=False),
    Column("platform_fee_bps", Integer, nullable=False),
    Column("delivery_address", Text, nullable=False),
    Column("delivery_pin", Text, nullable=False),
    Column("hold_id", UUID(as_uuid=True), nullable=False),
    Column("capture_id", UUID(as_uuid=True), nullable=True),
    Column("cancel_reason", Text, nullable=True),
    stamp("delivered_at", nullable=True),
    stamp("expires_at"),
    stamp("placed_at"),
    stamp("updated_at"),
    CheckConstraint(f"status IN {STATUSES}", name="status_known"),
    CheckConstraint("total_paise > 0", name="total_positive"),
    CheckConstraint("platform_fee_bps BETWEEN 0 AND 10000", name="fee_in_range"),
    CheckConstraint("delivery_pin ~ '^[1-9][0-9]{5}$'", name="pin_format"),
    CheckConstraint("char_length(delivery_address) BETWEEN 1 AND 500", name="address_length"),
    CheckConstraint("placed_by_role IN ('buyer', 'seller')", name="placed_by_known"),
    ForeignKeyConstraint(["store_id"], [stores.c.id]),
    ForeignKeyConstraint(["buyer_user_id"], [users.c.id]),
    ForeignKeyConstraint(["store_id", "hold_id"], [movements.c.store_id, movements.c.id]),
    ForeignKeyConstraint(["store_id", "capture_id"], [movements.c.store_id, movements.c.id]),
    UniqueConstraint("store_id", "id"),
    UniqueConstraint("hold_id"),
    UniqueConstraint("capture_id"),
    Index("ix_orders_buyer_page", "buyer_user_id", "placed_at", "id"),
    Index("ix_orders_store_page", "store_id", "placed_at", "id"),
    Index("ix_orders_status_expires_at", "status", "expires_at"),
    Index("ix_orders_status_delivered_at", "status", "delivered_at"),
)

order_lines = Table(
    "order_lines",
    metadata,
    Column("order_id", UUID(as_uuid=True), nullable=False),
    Column("position", Integer, nullable=False),
    Column("store_id", UUID(as_uuid=True), nullable=False),
    Column("variant_id", UUID(as_uuid=True), nullable=False),
    Column("label", Text, nullable=False),
    Column("quantity", Integer, nullable=False),
    Column("unit_price_paise", BigInteger, nullable=False),
    CheckConstraint("quantity BETWEEN 1 AND 10", name="quantity_in_range"),
    CheckConstraint("unit_price_paise > 0", name="unit_price_positive"),
    ForeignKeyConstraint(["store_id", "order_id"], [orders.c.store_id, orders.c.id]),
    ForeignKeyConstraint(["store_id", "variant_id"], [variants.c.store_id, variants.c.id]),
    PrimaryKeyConstraint("order_id", "position"),
)

order_events = Table(
    "order_events",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("order_id", UUID(as_uuid=True), nullable=False),
    Column("store_id", UUID(as_uuid=True), nullable=False),
    Column("from_status", Text, nullable=True),
    Column("to_status", Text, nullable=False),
    Column("reason", Text, nullable=True),
    Column("actor_role", Text, nullable=False),
    stamp("occurred_at"),
    ForeignKeyConstraint(["store_id", "order_id"], [orders.c.store_id, orders.c.id]),
    Index("ix_order_events_order_id", "order_id"),
)

storefront_variants = table(
    "storefront_variants",
    column("variant_id"),
    column("store_id"),
    column("label"),
    column("price_paise"),
    schema="catalog",
)
