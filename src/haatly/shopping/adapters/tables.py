from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Table,
    Text,
)
from sqlalchemy.dialects.postgresql import UUID

from haatly.catalog.public import catalog_metadata
from haatly.identity.public import identity_metadata
from haatly.platform.public import module_metadata

SCHEMA = "shopping"
metadata = module_metadata(SCHEMA)
users = identity_metadata.tables["identity.users"]
products = catalog_metadata.tables["catalog.products"]
variants = catalog_metadata.tables["catalog.variants"]


def moment(name: str) -> Column[datetime]:
    return Column(name, DateTime(timezone=True), nullable=False)


wishlist_items = Table(
    "wishlist_items",
    metadata,
    Column("user_id", UUID(as_uuid=True), ForeignKey(users.c.id), primary_key=True),
    Column("product_id", UUID(as_uuid=True), primary_key=True),
    Column("store_id", UUID(as_uuid=True), nullable=False),
    moment("created_at"),
    ForeignKeyConstraint(["store_id", "product_id"], [products.c.store_id, products.c.id]),
)

cart_lines = Table(
    "cart_lines",
    metadata,
    Column("user_id", UUID(as_uuid=True), ForeignKey(users.c.id), primary_key=True),
    Column("variant_id", UUID(as_uuid=True), primary_key=True),
    Column("store_id", UUID(as_uuid=True), nullable=False),
    Column("product_id", UUID(as_uuid=True), nullable=False),
    Column("quantity", Integer, nullable=False),
    moment("created_at"),
    moment("updated_at"),
    ForeignKeyConstraint(["store_id", "variant_id"], [variants.c.store_id, variants.c.id]),
    CheckConstraint("quantity BETWEEN 1 AND 10", name="quantity_in_range"),
)

addresses = Table(
    "addresses",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("user_id", UUID(as_uuid=True), ForeignKey(users.c.id), nullable=False),
    Column("label", Text, nullable=False),
    Column("name", Text, nullable=False),
    Column("phone", Text, nullable=False),
    Column("line", Text, nullable=False),
    Column("city", Text, nullable=False),
    Column("pin_code", Text, nullable=False),
    moment("created_at"),
    moment("updated_at"),
    CheckConstraint("pin_code ~ '^[1-9][0-9]{5}$'", name="pin_valid"),
    CheckConstraint("phone ~ '^[6-9][0-9]{9}$'", name="phone_valid"),
    Index("ix_addresses_user_id", "user_id"),
)
