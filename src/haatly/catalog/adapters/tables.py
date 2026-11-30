from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    Computed,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Table,
    Text,
    UniqueConstraint,
    column,
    table,
)
from sqlalchemy.dialects.postgresql import TSVECTOR, UUID

from haatly.catalog.domain.model import CATEGORIES, COLOURS, FABRICS
from haatly.platform.public import module_metadata
from haatly.stores.public import stores_metadata

SCHEMA = "catalog"
metadata = module_metadata(SCHEMA)
stores = stores_metadata.tables["stores.stores"]
SEARCH_DOCUMENT = (
    "setweight(to_tsvector('simple'::regconfig, title), 'A') || "
    "setweight(to_tsvector('simple'::regconfig, description), 'B')"
)


def listed(values: tuple[str, ...]) -> str:
    return "(" + ", ".join(f"'{value}'" for value in values) + ")"


def timestamp(name: str) -> Column[datetime]:
    return Column(name, DateTime(timezone=True), nullable=False)


products = Table(
    "products",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("store_id", UUID(as_uuid=True), ForeignKey(stores.c.id), nullable=False),
    Column("title", Text, nullable=False),
    Column("description", Text, nullable=False),
    Column("visibility", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column("search", TSVECTOR, Computed(SEARCH_DOCUMENT, persisted=True), nullable=True),
    Column("category", Text, nullable=False, server_default="other"),
    Column("fabric", Text, nullable=True),
    timestamp("created_at"),
    timestamp("updated_at"),
    UniqueConstraint("store_id", "id"),
    CheckConstraint("visibility IN ('public', 'members')", name="visibility_known"),
    CheckConstraint("status IN ('draft', 'active', 'archived')", name="status_known"),
    CheckConstraint(f"category IN {listed(CATEGORIES)}", name="category_known"),
    CheckConstraint(f"fabric IS NULL OR fabric IN {listed(FABRICS)}", name="fabric_known"),
    Index("ix_products_store_id_status", "store_id", "status"),
    Index("ix_products_category_created", "category", "created_at"),
    Index("ix_products_search", "search", postgresql_using="gin"),
    Index(
        "ix_products_title_trgm",
        "title",
        postgresql_using="gin",
        postgresql_ops={"title": "gin_trgm_ops"},
    ),
)

product_search = Table(
    "product_search",
    metadata,
    Column("product_id", UUID(as_uuid=True), primary_key=True),
    Column("store_id", UUID(as_uuid=True), nullable=False),
    Column("status", Text, nullable=False),
    Column("visibility", Text, nullable=False),
    Column("title", Text, nullable=False),
    Column("search", TSVECTOR, nullable=False),
    ForeignKeyConstraint(
        ["store_id", "product_id"], [products.c.store_id, products.c.id], ondelete="CASCADE"
    ),
    Index(
        "ix_product_search_search",
        "search",
        postgresql_using="gin",
        postgresql_with={"fastupdate": "off"},
    ),
    Index(
        "ix_product_search_title_trgm",
        "title",
        postgresql_using="gin",
        postgresql_ops={"title": "gin_trgm_ops"},
        postgresql_with={"fastupdate": "off"},
    ),
)

variants = Table(
    "variants",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("store_id", UUID(as_uuid=True), nullable=False),
    Column("product_id", UUID(as_uuid=True), nullable=False),
    Column("label", Text, nullable=False),
    Column("status", Text, nullable=False),
    timestamp("created_at"),
    timestamp("updated_at"),
    Column("size", Text, nullable=True),
    Column("colour", Text, nullable=True),
    UniqueConstraint("store_id", "id"),
    ForeignKeyConstraint(["store_id", "product_id"], [products.c.store_id, products.c.id]),
    CheckConstraint("status IN ('active', 'archived')", name="status_known"),
    CheckConstraint(f"colour IS NULL OR colour IN {listed(COLOURS)}", name="colour_known"),
    CheckConstraint("size IS NULL OR (length(size) BETWEEN 1 AND 20)", name="size_short"),
    Index("ix_variants_product_id", "product_id"),
)

variant_prices = Table(
    "variant_prices",
    metadata,
    Column("variant_id", UUID(as_uuid=True), primary_key=True),
    Column("store_id", UUID(as_uuid=True), nullable=False),
    Column("price_paise", BigInteger, nullable=False),
    timestamp("updated_at"),
    ForeignKeyConstraint(["store_id", "variant_id"], [variants.c.store_id, variants.c.id]),
    CheckConstraint("price_paise > 0 AND price_paise <= 100000000000", name="price_in_range"),
)

directory = table("directory", column("id"), column("name"), column("slug"), schema="stores")

storefront_products = table(
    "storefront_products",
    column("product_id"),
    column("store_id"),
    column("title"),
    column("description"),
    column("visibility"),
    column("search"),
    column("created_at"),
    column("category"),
    column("fabric"),
    schema=SCHEMA,
)

storefront_variants = table(
    "storefront_variants",
    column("variant_id"),
    column("product_id"),
    column("store_id"),
    column("label"),
    column("price_paise"),
    column("created_at"),
    column("size"),
    column("colour"),
    schema=SCHEMA,
)

product_images = Table(
    "product_images",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("store_id", UUID(as_uuid=True), nullable=False),
    Column("product_id", UUID(as_uuid=True), nullable=False),
    Column("key", Text, nullable=False, unique=True),
    Column("status", Text, nullable=False),
    Column("position", Integer, nullable=False),
    Column("width", Integer, nullable=False),
    Column("height", Integer, nullable=False),
    Column("uploaded_by", UUID(as_uuid=True), nullable=False),
    timestamp("created_at"),
    timestamp("updated_at"),
    ForeignKeyConstraint(["store_id", "product_id"], [products.c.store_id, products.c.id]),
    CheckConstraint("status IN ('uploading', 'ready', 'deleting')", name="status_known"),
    CheckConstraint("position >= 0 AND width > 0 AND height > 0", name="dimensions_positive"),
    Index("ix_product_images_product_id", "product_id", "position"),
)
