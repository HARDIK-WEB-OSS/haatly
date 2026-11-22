from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "ordering"
RUNTIME_ROLES = "haatly_app, haatly_ops"
STATUSES = (
    "('pending_payment', 'paid', 'expired', 'cancelled', 'refund_pending', 'refunded', "
    "'shipped', 'delivered')"
)
LEGAL_MOVES = (
    "('pending_payment', 'paid'), ('pending_payment', 'expired'), "
    "('pending_payment', 'cancelled'), ('pending_payment', 'refund_pending'), "
    "('expired', 'refund_pending'), ('cancelled', 'refund_pending'), ('paid', 'shipped'), "
    "('paid', 'refund_pending'), ('shipped', 'delivered'), ('refund_pending', 'refunded')"
)
IS_SYSTEM = "platform.actor_role() = 'system'"
PLACER = (
    "buyer_user_id = platform.actor_user_id() AND placed_by_role = platform.actor_role() "
    "AND placed_by_store_id IS NOT DISTINCT FROM platform.actor_store_id()"
)
BUYER = "buyer_user_id = platform.actor_user_id() AND platform.actor_role() IN ('buyer', 'seller')"
SELLER = "platform.actor_role() = 'seller' AND store_id = platform.actor_store_id()"
ADMIN = "platform.actor_role() = 'admin'"
PLACED = f"{PLACER} AND status = 'pending_payment' AND platform.actor_role() IN ('buyer', 'seller')"
ORDER_VISIBLE = "EXISTS (SELECT 1 FROM ordering.orders AS parent WHERE parent.id = order_id)"
POLICIES = (
    ("orders_system", "orders", "ALL", IS_SYSTEM, IS_SYSTEM),
    ("orders_buyer_read", "orders", "SELECT", BUYER, None),
    ("orders_placer_place", "orders", "INSERT", None, PLACED),
    ("orders_placer_update", "orders", "UPDATE", PLACER, PLACER),
    ("orders_seller_read", "orders", "SELECT", SELLER, None),
    ("orders_seller_update", "orders", "UPDATE", SELLER, SELLER),
    ("orders_admin_read", "orders", "SELECT", ADMIN, None),
    ("order_lines_system", "order_lines", "ALL", IS_SYSTEM, IS_SYSTEM),
    ("order_lines_read", "order_lines", "SELECT", ORDER_VISIBLE, None),
    ("order_lines_record", "order_lines", "INSERT", None, ORDER_VISIBLE),
    ("order_events_system", "order_events", "ALL", IS_SYSTEM, IS_SYSTEM),
    ("order_events_read", "order_events", "SELECT", ORDER_VISIBLE, None),
    ("order_events_record", "order_events", "INSERT", None, ORDER_VISIBLE),
)
TRANSITION_GUARD = f"""
CREATE FUNCTION ordering.guard_transition() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status IS DISTINCT FROM OLD.status
       AND (OLD.status, NEW.status) NOT IN ({LEGAL_MOVES}) THEN
        RAISE EXCEPTION 'illegal order transition' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$
"""


def policy_sql(name: str, table: str, command: str, using: str | None, check: str | None) -> str:
    using_clause = "" if using is None else f" USING ({using})"
    check_clause = "" if check is None else f" WITH CHECK ({check})"
    return f"CREATE POLICY {name} ON {SCHEMA}.{table} FOR {command}{using_clause}{check_clause}"


def stamp(name: str, nullable: bool = False) -> sa.Column[datetime]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def create_orders() -> None:
    op.create_table(
        "orders",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("store_id", sa.UUID(), nullable=False),
        sa.Column("buyer_user_id", sa.UUID(), nullable=False),
        sa.Column("placed_by_role", sa.Text(), nullable=False),
        sa.Column("placed_by_store_id", sa.UUID(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("total_paise", sa.BigInteger(), nullable=False),
        sa.Column("platform_fee_bps", sa.Integer(), nullable=False),
        sa.Column("delivery_address", sa.Text(), nullable=False),
        sa.Column("delivery_pin", sa.Text(), nullable=False),
        sa.Column("hold_id", sa.UUID(), nullable=False),
        sa.Column("capture_id", sa.UUID(), nullable=True),
        sa.Column("cancel_reason", sa.Text(), nullable=True),
        stamp("expires_at"),
        stamp("placed_at"),
        stamp("updated_at"),
        sa.CheckConstraint(f"status IN {STATUSES}", name=op.f("ck_orders_status_known")),
        sa.CheckConstraint("total_paise > 0", name=op.f("ck_orders_total_positive")),
        sa.CheckConstraint(
            "platform_fee_bps BETWEEN 0 AND 10000", name=op.f("ck_orders_fee_in_range")
        ),
        sa.CheckConstraint("delivery_pin ~ '^[1-9][0-9]{5}$'", name=op.f("ck_orders_pin_format")),
        sa.CheckConstraint(
            "char_length(delivery_address) BETWEEN 1 AND 500",
            name=op.f("ck_orders_address_length"),
        ),
        sa.CheckConstraint(
            "placed_by_role IN ('buyer', 'seller')", name=op.f("ck_orders_placed_by_known")
        ),
        sa.ForeignKeyConstraint(
            ["store_id"], ["stores.stores.id"], name=op.f("fk_orders_store_id_stores")
        ),
        sa.ForeignKeyConstraint(
            ["buyer_user_id"], ["identity.users.id"], name=op.f("fk_orders_buyer_user_id_users")
        ),
        sa.ForeignKeyConstraint(
            ["store_id", "hold_id"],
            ["inventory.movements.store_id", "inventory.movements.id"],
            name=op.f("fk_orders_store_id_hold_id_movements"),
        ),
        sa.ForeignKeyConstraint(
            ["store_id", "capture_id"],
            ["inventory.movements.store_id", "inventory.movements.id"],
            name=op.f("fk_orders_store_id_capture_id_movements"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_orders")),
        sa.UniqueConstraint("store_id", "id", name=op.f("uq_orders_store_id_id")),
        sa.UniqueConstraint("hold_id", name=op.f("uq_orders_hold_id")),
        sa.UniqueConstraint("capture_id", name=op.f("uq_orders_capture_id")),
        schema=SCHEMA,
    )
    for name, columns in (
        ("ix_orders_buyer_page", ["buyer_user_id", "placed_at", "id"]),
        ("ix_orders_store_page", ["store_id", "placed_at", "id"]),
        ("ix_orders_status_expires_at", ["status", "expires_at"]),
    ):
        op.create_index(name, "orders", columns, schema=SCHEMA)


def create_lines_and_events() -> None:
    op.create_table(
        "order_lines",
        sa.Column("order_id", sa.UUID(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("store_id", sa.UUID(), nullable=False),
        sa.Column("variant_id", sa.UUID(), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("unit_price_paise", sa.BigInteger(), nullable=False),
        sa.CheckConstraint(
            "quantity BETWEEN 1 AND 10", name=op.f("ck_order_lines_quantity_in_range")
        ),
        sa.CheckConstraint("unit_price_paise > 0", name=op.f("ck_order_lines_unit_price_positive")),
        sa.ForeignKeyConstraint(
            ["store_id", "order_id"],
            ["ordering.orders.store_id", "ordering.orders.id"],
            name=op.f("fk_order_lines_store_id_order_id_orders"),
        ),
        sa.ForeignKeyConstraint(
            ["store_id", "variant_id"],
            ["catalog.variants.store_id", "catalog.variants.id"],
            name=op.f("fk_order_lines_store_id_variant_id_variants"),
        ),
        sa.PrimaryKeyConstraint("order_id", "position", name=op.f("pk_order_lines")),
        schema=SCHEMA,
    )
    op.create_table(
        "order_events",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("order_id", sa.UUID(), nullable=False),
        sa.Column("store_id", sa.UUID(), nullable=False),
        sa.Column("from_status", sa.Text(), nullable=True),
        sa.Column("to_status", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("actor_role", sa.Text(), nullable=False),
        stamp("occurred_at"),
        sa.ForeignKeyConstraint(
            ["store_id", "order_id"],
            ["ordering.orders.store_id", "ordering.orders.id"],
            name=op.f("fk_order_events_store_id_order_id_orders"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_order_events")),
        schema=SCHEMA,
    )
    op.create_index("ix_order_events_order_id", "order_events", ["order_id"], schema=SCHEMA)


def secure() -> None:
    for table in ("orders", "order_lines", "order_events"):
        op.execute(f"ALTER TABLE {SCHEMA}.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {SCHEMA}.{table} FORCE ROW LEVEL SECURITY")
    for policy in POLICIES:
        op.execute(policy_sql(*policy))
    op.execute("REVOKE UPDATE ON ordering.orders FROM haatly_app")
    op.execute(
        "GRANT UPDATE (status, capture_id, cancel_reason, updated_at) ON ordering.orders "
        "TO haatly_app"
    )
    op.execute(
        "REVOKE UPDATE, DELETE ON ordering.order_lines, ordering.order_events FROM haatly_app"
    )
    op.execute(TRANSITION_GUARD)
    op.execute(
        "CREATE TRIGGER orders_transition_guard BEFORE UPDATE ON ordering.orders "
        "FOR EACH ROW EXECUTE FUNCTION ordering.guard_transition()"
    )


def upgrade() -> None:
    op.execute(f"CREATE SCHEMA {SCHEMA}")
    op.execute(f"REVOKE ALL ON SCHEMA {SCHEMA} FROM PUBLIC")
    op.execute(f"GRANT USAGE ON SCHEMA {SCHEMA} TO {RUNTIME_ROLES}")
    create_orders()
    create_lines_and_events()
    secure()


def downgrade() -> None:
    op.execute(f"DROP SCHEMA {SCHEMA} CASCADE")
