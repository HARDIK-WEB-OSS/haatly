from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "shopping"
RUNTIME_ROLES = "haatly_app, haatly_ops"
SYSTEM = "platform.actor_role() = 'system'"
MINE = "user_id = platform.actor_user_id()"
TABLES = ("wishlist_items", "cart_lines", "addresses")
FORGET = """
CREATE FUNCTION shopping.forget_user() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    PERFORM set_config('app.role', 'system', true);
    DELETE FROM shopping.cart_lines WHERE user_id = NEW.id;
    DELETE FROM shopping.wishlist_items WHERE user_id = NEW.id;
    DELETE FROM shopping.addresses WHERE user_id = NEW.id;
    RETURN NEW;
END;
$$
"""
FORGET_TRIGGER = """
CREATE TRIGGER forget_shopping AFTER UPDATE OF deleted_at ON identity.users
FOR EACH ROW WHEN (OLD.deleted_at IS NULL AND NEW.deleted_at IS NOT NULL)
EXECUTE FUNCTION shopping.forget_user()
"""


def timestamps() -> list[sa.Column[Any]]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    ]


def create_wishlist() -> None:
    op.create_table(
        "wishlist_items",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("product_id", sa.UUID(), nullable=False),
        sa.Column("store_id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["identity.users.id"], name=op.f("fk_wishlist_items_user_id_users")
        ),
        sa.ForeignKeyConstraint(
            ["store_id", "product_id"],
            ["catalog.products.store_id", "catalog.products.id"],
            name=op.f("fk_wishlist_items_store_id_products"),
        ),
        sa.PrimaryKeyConstraint("user_id", "product_id", name=op.f("pk_wishlist_items")),
        schema=SCHEMA,
    )


def create_cart() -> None:
    op.create_table(
        "cart_lines",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("variant_id", sa.UUID(), nullable=False),
        sa.Column("store_id", sa.UUID(), nullable=False),
        sa.Column("product_id", sa.UUID(), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        *timestamps(),
        sa.CheckConstraint(
            "quantity BETWEEN 1 AND 10", name=op.f("ck_cart_lines_quantity_in_range")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["identity.users.id"], name=op.f("fk_cart_lines_user_id_users")
        ),
        sa.ForeignKeyConstraint(
            ["store_id", "variant_id"],
            ["catalog.variants.store_id", "catalog.variants.id"],
            name=op.f("fk_cart_lines_store_id_variants"),
        ),
        sa.PrimaryKeyConstraint("user_id", "variant_id", name=op.f("pk_cart_lines")),
        schema=SCHEMA,
    )


def create_addresses() -> None:
    op.create_table(
        "addresses",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("phone", sa.Text(), nullable=False),
        sa.Column("line", sa.Text(), nullable=False),
        sa.Column("city", sa.Text(), nullable=False),
        sa.Column("pin_code", sa.Text(), nullable=False),
        *timestamps(),
        sa.CheckConstraint("pin_code ~ '^[1-9][0-9]{5}$'", name=op.f("ck_addresses_pin_valid")),
        sa.CheckConstraint("phone ~ '^[6-9][0-9]{9}$'", name=op.f("ck_addresses_phone_valid")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["identity.users.id"], name=op.f("fk_addresses_user_id_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_addresses")),
        schema=SCHEMA,
    )
    op.create_index("ix_addresses_user_id", "addresses", ["user_id"], schema=SCHEMA)


def secure(table: str) -> None:
    op.execute(f"ALTER TABLE {SCHEMA}.{table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {SCHEMA}.{table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_system ON {SCHEMA}.{table} FOR ALL "
        f"USING ({SYSTEM}) WITH CHECK ({SYSTEM})"
    )
    op.execute(
        f"CREATE POLICY {table}_mine ON {SCHEMA}.{table} FOR ALL USING ({MINE}) WITH CHECK ({MINE})"
    )


def upgrade() -> None:
    op.execute(f"CREATE SCHEMA {SCHEMA}")
    op.execute(f"REVOKE ALL ON SCHEMA {SCHEMA} FROM PUBLIC")
    op.execute(f"GRANT USAGE ON SCHEMA {SCHEMA} TO {RUNTIME_ROLES}")
    create_wishlist()
    create_cart()
    create_addresses()
    for table in TABLES:
        secure(table)
    op.execute(FORGET)
    op.execute("REVOKE EXECUTE ON FUNCTION shopping.forget_user() FROM PUBLIC, haatly_app")
    op.execute(FORGET_TRIGGER)
    op.add_column(
        "store_locations",
        sa.Column("delivery_radius_km", sa.SmallInteger(), nullable=False, server_default="10"),
        schema="discovery",
    )
    op.create_check_constraint(
        op.f("ck_store_locations_delivery_radius_in_range"),
        "store_locations",
        "delivery_radius_km BETWEEN 1 AND 100",
        schema="discovery",
    )
    op.execute("GRANT UPDATE (delivery_radius_km) ON discovery.store_locations TO haatly_app")


def downgrade() -> None:
    op.drop_column("store_locations", "delivery_radius_km", schema="discovery")
    op.execute("DROP TRIGGER forget_shopping ON identity.users")
    op.execute(f"DROP SCHEMA {SCHEMA} CASCADE")
