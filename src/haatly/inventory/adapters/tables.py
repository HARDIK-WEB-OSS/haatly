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
)
from sqlalchemy.dialects.postgresql import UUID

from haatly.catalog.public import catalog_metadata
from haatly.platform.public import module_metadata
from haatly.stores.public import stores_metadata

SCHEMA = "inventory"
metadata = module_metadata(SCHEMA)
stores = stores_metadata.tables["stores.stores"]
variants = catalog_metadata.tables["catalog.variants"]

movements = Table(
    "movements",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("store_id", UUID(as_uuid=True), nullable=False),
    Column("kind", Text, nullable=False),
    Column("hold_id", UUID(as_uuid=True), nullable=True),
    Column("position", Integer, nullable=True),
    Column("status", Text, nullable=False),
    Column("result_code", Text, nullable=True),
    Column("actor_role", Text, nullable=False),
    Column("actor_user_id", UUID(as_uuid=True), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("settled_at", DateTime(timezone=True), nullable=True),
    CheckConstraint(
        "kind IN ('receipt', 'write_down', 'hold', 'capture', 'release', 'restock')",
        name="kind_known",
    ),
    CheckConstraint("status IN ('pending', 'applied', 'rejected', 'flagged')", name="status_known"),
    CheckConstraint(
        "(kind IN ('capture', 'release')) = (hold_id IS NOT NULL)",
        name="hold_only_when_resolving",
    ),
    CheckConstraint(
        "(kind = 'release') = (position IS NOT NULL)", name="position_only_when_releasing"
    ),
    CheckConstraint("(status = 'pending') = (settled_at IS NULL)", name="settled_unless_pending"),
    ForeignKeyConstraint(["store_id"], [stores.c.id]),
    ForeignKeyConstraint(
        ["store_id", "hold_id"], ["inventory.movements.store_id", "inventory.movements.id"]
    ),
    UniqueConstraint("store_id", "id"),
    Index("ix_movements_hold_id", "hold_id"),
)

movement_lines = Table(
    "movement_lines",
    metadata,
    Column("movement_id", UUID(as_uuid=True), nullable=False),
    Column("position", Integer, nullable=False),
    Column("store_id", UUID(as_uuid=True), nullable=False),
    Column("variant_id", UUID(as_uuid=True), nullable=False),
    Column("quantity", Integer, nullable=False),
    CheckConstraint("quantity BETWEEN 1 AND 100000", name="quantity_in_range"),
    ForeignKeyConstraint(
        ["store_id", "movement_id"], ["inventory.movements.store_id", "inventory.movements.id"]
    ),
    ForeignKeyConstraint(["store_id", "variant_id"], [variants.c.store_id, variants.c.id]),
    PrimaryKeyConstraint("movement_id", "position"),
)

stock_levels = Table(
    "stock_levels",
    metadata,
    Column("variant_id", UUID(as_uuid=True), primary_key=True),
    Column("store_id", UUID(as_uuid=True), nullable=False),
    Column("on_hand", BigInteger, nullable=False),
    Column("held", BigInteger, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["store_id", "variant_id"], [variants.c.store_id, variants.c.id]),
    Index("ix_stock_levels_store_id", "store_id"),
)
