from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_STATUSES = (
    "('pending_payment', 'paid', 'expired', 'cancelled', 'refund_pending', 'refunded', "
    "'shipped', 'delivered')"
)
NEW_STATUSES = OLD_STATUSES[:-1] + ", 'return_requested', 'completed')"
OLD_MOVES = (
    "('pending_payment', 'paid'), ('pending_payment', 'expired'), "
    "('pending_payment', 'cancelled'), ('pending_payment', 'refund_pending'), "
    "('expired', 'refund_pending'), ('cancelled', 'refund_pending'), ('paid', 'shipped'), "
    "('paid', 'refund_pending'), ('shipped', 'delivered'), ('refund_pending', 'refunded')"
)
NEW_MOVES = (
    OLD_MOVES + ", ('delivered', 'return_requested'), ('delivered', 'completed'), "
    "('return_requested', 'refund_pending'), ('return_requested', 'completed')"
)
GUARD = """
CREATE OR REPLACE FUNCTION ordering.guard_transition() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status IS DISTINCT FROM OLD.status
       AND (OLD.status, NEW.status) NOT IN ({moves}) THEN
        RAISE EXCEPTION 'illegal order transition' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$
"""
OLD_KINDS = "('receipt', 'write_down', 'hold', 'capture', 'release')"
NEW_KINDS = "('receipt', 'write_down', 'hold', 'capture', 'release', 'restock')"
STORE_SELLER = "platform.actor_role() = 'seller' AND store_id = platform.actor_store_id()"
CREATOR = (
    "actor_role = platform.actor_role() "
    "AND actor_user_id IS NOT DISTINCT FROM platform.actor_user_id()"
)
SELLER_RECORD = (
    "CREATE POLICY movements_seller_record ON inventory.movements FOR INSERT "
    f"WITH CHECK ({STORE_SELLER} AND kind IN {{kinds}} AND {CREATOR})"
)
IS_SYSTEM = "platform.actor_role() = 'system'"
PLACER = (
    "buyer_user_id = platform.actor_user_id() AND placed_by_role = platform.actor_role() "
    "AND placed_by_store_id IS NOT DISTINCT FROM platform.actor_store_id()"
)
RETURN_POLICIES = (
    ("returns_system", "ALL", IS_SYSTEM, IS_SYSTEM),
    ("returns_placer_read", "SELECT", PLACER, None),
    ("returns_placer_request", "INSERT", None, PLACER),
    ("returns_placer_update", "UPDATE", PLACER, PLACER),
    ("returns_seller_read", "SELECT", STORE_SELLER, None),
    ("returns_seller_update", "UPDATE", STORE_SELLER, STORE_SELLER),
)


def swap_order_rules(statuses: str, moves: str) -> None:
    op.drop_constraint("ck_orders_status_known", "orders", schema="ordering")
    op.create_check_constraint(
        op.f("ck_orders_status_known"), "orders", f"status IN {statuses}", schema="ordering"
    )
    op.execute(GUARD.format(moves=moves))


def swap_movement_kinds(kinds: str, seller_kinds: str) -> None:
    op.drop_constraint("ck_movements_kind_known", "movements", schema="inventory")
    op.create_check_constraint(
        op.f("ck_movements_kind_known"), "movements", f"kind IN {kinds}", schema="inventory"
    )
    op.execute("DROP POLICY movements_seller_record ON inventory.movements")
    op.execute(SELLER_RECORD.format(kinds=seller_kinds))


def create_returns() -> None:
    op.create_table(
        "returns",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("order_id", sa.UUID(), nullable=False),
        sa.Column("store_id", sa.UUID(), nullable=False),
        sa.Column("buyer_user_id", sa.UUID(), nullable=False),
        sa.Column("placed_by_role", sa.Text(), nullable=False),
        sa.Column("placed_by_store_id", sa.UUID(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('requested', 'approved', 'received', 'refunded', 'rejected')",
            name=op.f("ck_returns_status_known"),
        ),
        sa.CheckConstraint(
            "char_length(reason) BETWEEN 1 AND 500", name=op.f("ck_returns_reason_length")
        ),
        sa.ForeignKeyConstraint(
            ["store_id", "order_id"],
            ["ordering.orders.store_id", "ordering.orders.id"],
            name=op.f("fk_returns_store_id_order_id_orders"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_returns")),
        sa.UniqueConstraint("order_id", name=op.f("uq_returns_order_id")),
        schema="payments",
    )
    op.execute("ALTER TABLE payments.returns ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE payments.returns FORCE ROW LEVEL SECURITY")
    for name, command, using, check in RETURN_POLICIES:
        using_clause = "" if using is None else f" USING ({using})"
        check_clause = "" if check is None else f" WITH CHECK ({check})"
        op.execute(
            f"CREATE POLICY {name} ON payments.returns FOR {command}{using_clause}{check_clause}"
        )
    op.execute("REVOKE UPDATE, DELETE ON payments.returns FROM haatly_app")
    op.execute("GRANT UPDATE (status, updated_at) ON payments.returns TO haatly_app")


def create_settlements() -> None:
    op.create_table(
        "settlements",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("provider_settlement_id", sa.Text(), nullable=False),
        sa.Column("net_paise", sa.BigInteger(), nullable=False),
        sa.Column("fee_paise", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "net_paise >= 0 AND fee_paise >= 0 AND net_paise + fee_paise > 0",
            name=op.f("ck_settlements_amounts_valid"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_settlements")),
        sa.UniqueConstraint(
            "provider_settlement_id", name=op.f("uq_settlements_provider_settlement_id")
        ),
        schema="payments",
    )
    op.execute("ALTER TABLE payments.settlements ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE payments.settlements FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY settlements_system ON payments.settlements FOR ALL "
        "USING (platform.actor_role() = 'system') WITH CHECK (platform.actor_role() = 'system')"
    )
    op.execute(
        "CREATE POLICY settlements_admin_read ON payments.settlements FOR SELECT "
        "USING (platform.actor_role() = 'admin')"
    )


def extend_payments() -> None:
    op.add_column(
        "payments", sa.Column("fee_paise", sa.BigInteger(), nullable=True), schema="payments"
    )
    op.execute("GRANT UPDATE (fee_paise) ON payments.payments TO haatly_app")
    op.add_column("refunds", sa.Column("request_key", sa.Text(), nullable=True), schema="payments")
    op.execute("UPDATE payments.refunds SET request_key = 'full' WHERE request_key IS NULL")
    op.alter_column("refunds", "request_key", nullable=False, schema="payments")
    op.add_column("refunds", sa.Column("return_id", sa.UUID(), nullable=True), schema="payments")
    op.add_column(
        "refunds", sa.Column("fee_paise", sa.BigInteger(), nullable=True), schema="payments"
    )
    op.execute("GRANT UPDATE (fee_paise) ON payments.refunds TO haatly_app")
    op.create_unique_constraint(
        op.f("uq_refunds_payment_id_request_key"),
        "refunds",
        ["payment_id", "request_key"],
        schema="payments",
    )
    op.create_foreign_key(
        op.f("fk_refunds_return_id_returns"),
        "refunds",
        "returns",
        ["return_id"],
        ["id"],
        source_schema="payments",
        referent_schema="payments",
    )


def upgrade() -> None:
    swap_order_rules(NEW_STATUSES, NEW_MOVES)
    op.add_column(
        "orders",
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        schema="ordering",
    )
    op.execute("GRANT UPDATE (delivered_at) ON ordering.orders TO haatly_app")
    op.create_index(
        "ix_orders_status_delivered_at", "orders", ["status", "delivered_at"], schema="ordering"
    )
    swap_movement_kinds(NEW_KINDS, "('receipt', 'write_down', 'restock')")
    create_returns()
    create_settlements()
    extend_payments()


def downgrade() -> None:
    op.drop_constraint("fk_refunds_return_id_returns", "refunds", schema="payments")
    op.drop_constraint("uq_refunds_payment_id_request_key", "refunds", schema="payments")
    for column in ("fee_paise", "return_id", "request_key"):
        op.drop_column("refunds", column, schema="payments")
    op.drop_column("payments", "fee_paise", schema="payments")
    op.drop_table("settlements", schema="payments")
    op.drop_table("returns", schema="payments")
    swap_movement_kinds(OLD_KINDS, "('receipt', 'write_down')")
    op.drop_index("ix_orders_status_delivered_at", "orders", schema="ordering")
    op.drop_column("orders", "delivered_at", schema="ordering")
    swap_order_rules(OLD_STATUSES, OLD_MOVES)
