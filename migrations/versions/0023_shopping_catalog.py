from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CATEGORIES = (
    "sarees",
    "kurtas",
    "suits",
    "lehengas",
    "dupattas",
    "fabrics",
    "men",
    "kids",
    "home",
    "other",
)
FABRICS = (
    "cotton",
    "silk",
    "linen",
    "georgette",
    "chiffon",
    "crepe",
    "rayon",
    "wool",
    "khadi",
    "polyester",
    "blend",
    "other",
)
COLOURS = (
    "red",
    "maroon",
    "pink",
    "orange",
    "yellow",
    "gold",
    "green",
    "teal",
    "blue",
    "navy",
    "purple",
    "black",
    "white",
    "cream",
    "beige",
    "brown",
    "grey",
    "silver",
    "multi",
)

STOREFRONT_PRODUCTS = """
CREATE VIEW catalog.storefront_products WITH (security_invoker = true) AS
SELECT id AS product_id, store_id, title, description, visibility, search, created_at,
    category, fabric
FROM catalog.products
WHERE status = 'active'
"""

STOREFRONT_VARIANTS = """
CREATE VIEW catalog.storefront_variants WITH (security_invoker = true) AS
SELECT v.id AS variant_id, v.product_id, v.store_id, v.label, p.price_paise, v.created_at,
    v.size, v.colour
FROM catalog.variants AS v
LEFT JOIN catalog.variant_prices AS p ON p.variant_id = v.id AND p.store_id = v.store_id
WHERE v.status = 'active'
"""

OLD_STOREFRONT_PRODUCTS = """
CREATE VIEW catalog.storefront_products WITH (security_invoker = true) AS
SELECT id AS product_id, store_id, title, description, visibility, search, created_at
FROM catalog.products
WHERE status = 'active'
"""

OLD_STOREFRONT_VARIANTS = """
CREATE VIEW catalog.storefront_variants WITH (security_invoker = true) AS
SELECT v.id AS variant_id, v.product_id, v.store_id, v.label, p.price_paise, v.created_at
FROM catalog.variants AS v
LEFT JOIN catalog.variant_prices AS p ON p.variant_id = v.id AND p.store_id = v.store_id
WHERE v.status = 'active'
"""

STOCK_STATES = """
CREATE FUNCTION inventory.stock_states(wanted uuid[])
RETURNS TABLE (variant_id uuid, state text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    caller text := current_setting('app.role', true);
    readable uuid[];
BEGIN
    SELECT coalesce(array_agg(shown.id), '{}') INTO readable
    FROM catalog.variants AS shown
    WHERE shown.id = ANY(wanted) AND shown.status = 'active';
    PERFORM set_config('app.role', 'system', true);
    RETURN QUERY
    SELECT wanted_id,
        CASE
            WHEN coalesce(level.on_hand - level.held, 0) <= 0 THEN 'out_of_stock'
            WHEN level.on_hand - level.held <= 3 THEN 'low'
            ELSE 'in_stock'
        END
    FROM unnest(readable) AS wanted_id
    LEFT JOIN inventory.stock_levels AS level ON level.variant_id = wanted_id;
    PERFORM set_config('app.role', coalesce(caller, ''), true);
END;
$$
"""
RUNTIME_ROLES = "haatly_app, haatly_ops"


def listed(values: tuple[str, ...]) -> str:
    return "(" + ", ".join(f"'{value}'" for value in values) + ")"


def add_columns() -> None:
    op.add_column(
        "products",
        sa.Column("category", sa.Text(), nullable=False, server_default="other"),
        schema="catalog",
    )
    op.add_column("products", sa.Column("fabric", sa.Text(), nullable=True), schema="catalog")
    op.add_column("variants", sa.Column("size", sa.Text(), nullable=True), schema="catalog")
    op.add_column("variants", sa.Column("colour", sa.Text(), nullable=True), schema="catalog")
    op.create_check_constraint(
        op.f("ck_products_category_known"),
        "products",
        f"category IN {listed(CATEGORIES)}",
        schema="catalog",
    )
    op.create_check_constraint(
        op.f("ck_products_fabric_known"),
        "products",
        f"fabric IS NULL OR fabric IN {listed(FABRICS)}",
        schema="catalog",
    )
    op.create_check_constraint(
        op.f("ck_variants_colour_known"),
        "variants",
        f"colour IS NULL OR colour IN {listed(COLOURS)}",
        schema="catalog",
    )
    op.create_check_constraint(
        op.f("ck_variants_size_short"),
        "variants",
        "size IS NULL OR (length(size) BETWEEN 1 AND 20)",
        schema="catalog",
    )
    op.create_index(
        "ix_products_category_created", "products", ["category", "created_at"], schema="catalog"
    )


def recreate_views(products: str, variants: str) -> None:
    op.execute("DROP VIEW catalog.storefront_variants")
    op.execute("DROP VIEW catalog.storefront_products")
    op.execute(products)
    op.execute(variants)
    op.execute(f"GRANT SELECT ON catalog.storefront_products TO {RUNTIME_ROLES}")
    op.execute(f"GRANT SELECT ON catalog.storefront_variants TO {RUNTIME_ROLES}")


def upgrade() -> None:
    add_columns()
    recreate_views(STOREFRONT_PRODUCTS, STOREFRONT_VARIANTS)
    op.execute("GRANT UPDATE (category, fabric) ON catalog.products TO haatly_app")
    op.execute("GRANT UPDATE (size, colour) ON catalog.variants TO haatly_app")
    op.execute(STOCK_STATES)
    op.execute("REVOKE EXECUTE ON FUNCTION inventory.stock_states(uuid[]) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION inventory.stock_states(uuid[]) TO {RUNTIME_ROLES}")


def downgrade() -> None:
    op.execute("DROP FUNCTION inventory.stock_states(uuid[])")
    recreate_views(OLD_STOREFRONT_PRODUCTS, OLD_STOREFRONT_VARIANTS)
    op.drop_index("ix_products_category_created", "products", schema="catalog")
    for table, column in (
        ("variants", "colour"),
        ("variants", "size"),
        ("products", "fabric"),
        ("products", "category"),
    ):
        op.drop_column(table, column, schema="catalog")
