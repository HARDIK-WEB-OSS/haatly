from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "inventory"
RUNTIME_ROLES = "haatly_app, haatly_ops"
KINDS = "('receipt', 'write_down', 'hold', 'capture', 'release')"
IS_SYSTEM = "platform.actor_role() = 'system'"
STORE_SELLER = "platform.actor_role() = 'seller' AND store_id = platform.actor_store_id()"
CREATOR = (
    "actor_role = platform.actor_role() "
    "AND actor_user_id IS NOT DISTINCT FROM platform.actor_user_id()"
)
SELLER_CHANGE = f"{STORE_SELLER} AND kind IN ('receipt', 'write_down') AND {CREATOR}"
ORDER_CHANGE = (
    "platform.actor_role() IN ('buyer', 'seller', 'admin') "
    f"AND kind IN ('hold', 'capture', 'release') AND {CREATOR}"
)
MOVEMENT_VISIBLE = (
    "EXISTS (SELECT 1 FROM inventory.movements AS parent WHERE parent.id = movement_id)"
)
POLICIES = (
    ("movements_system", "movements", "ALL", IS_SYSTEM, IS_SYSTEM),
    ("movements_seller_read", "movements", "SELECT", STORE_SELLER, None),
    ("movements_creator_read", "movements", "SELECT", CREATOR, None),
    ("movements_seller_record", "movements", "INSERT", None, SELLER_CHANGE),
    ("movements_order_record", "movements", "INSERT", None, ORDER_CHANGE),
    ("movement_lines_system", "movement_lines", "ALL", IS_SYSTEM, IS_SYSTEM),
    ("movement_lines_read", "movement_lines", "SELECT", MOVEMENT_VISIBLE, None),
    ("movement_lines_record", "movement_lines", "INSERT", None, MOVEMENT_VISIBLE),
    ("stock_levels_system", "stock_levels", "ALL", IS_SYSTEM, IS_SYSTEM),
    ("stock_levels_seller_read", "stock_levels", "SELECT", STORE_SELLER, None),
)


def policy_sql(name: str, table: str, command: str, using: str | None, check: str | None) -> str:
    using_clause = "" if using is None else f" USING ({using})"
    check_clause = "" if check is None else f" WITH CHECK ({check})"
    return f"CREATE POLICY {name} ON {SCHEMA}.{table} FOR {command}{using_clause}{check_clause}"


def create_movements() -> None:
    op.create_table(
        "movements",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("store_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("hold_id", sa.UUID(), nullable=True),
        sa.Column("position", sa.Integer(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("result_code", sa.Text(), nullable=True),
        sa.Column("actor_role", sa.Text(), nullable=False),
        sa.Column("actor_user_id", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(f"kind IN {KINDS}", name=op.f("ck_movements_kind_known")),
        sa.CheckConstraint(
            "status IN ('pending', 'applied', 'rejected', 'flagged')",
            name=op.f("ck_movements_status_known"),
        ),
        sa.CheckConstraint(
            "(kind IN ('capture', 'release')) = (hold_id IS NOT NULL)",
            name=op.f("ck_movements_hold_only_when_resolving"),
        ),
        sa.CheckConstraint(
            "(kind = 'release') = (position IS NOT NULL)",
            name=op.f("ck_movements_position_only_when_releasing"),
        ),
        sa.CheckConstraint(
            "(status = 'pending') = (settled_at IS NULL)",
            name=op.f("ck_movements_settled_unless_pending"),
        ),
        sa.ForeignKeyConstraint(
            ["store_id"], ["stores.stores.id"], name=op.f("fk_movements_store_id_stores")
        ),
        sa.ForeignKeyConstraint(
            ["store_id", "hold_id"],
            ["inventory.movements.store_id", "inventory.movements.id"],
            name=op.f("fk_movements_store_id_hold_id_movements"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_movements")),
        sa.UniqueConstraint("store_id", "id", name=op.f("uq_movements_store_id_id")),
        schema=SCHEMA,
    )
    op.create_index("ix_movements_hold_id", "movements", ["hold_id"], schema=SCHEMA)


def create_lines_and_levels() -> None:
    op.create_table(
        "movement_lines",
        sa.Column("movement_id", sa.UUID(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("store_id", sa.UUID(), nullable=False),
        sa.Column("variant_id", sa.UUID(), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "quantity BETWEEN 1 AND 100000", name=op.f("ck_movement_lines_quantity_in_range")
        ),
        sa.ForeignKeyConstraint(
            ["store_id", "movement_id"],
            ["inventory.movements.store_id", "inventory.movements.id"],
            name=op.f("fk_movement_lines_store_id_movement_id_movements"),
        ),
        sa.ForeignKeyConstraint(
            ["store_id", "variant_id"],
            ["catalog.variants.store_id", "catalog.variants.id"],
            name=op.f("fk_movement_lines_store_id_variant_id_variants"),
        ),
        sa.PrimaryKeyConstraint("movement_id", "position", name=op.f("pk_movement_lines")),
        schema=SCHEMA,
    )
    op.create_table(
        "stock_levels",
        sa.Column("variant_id", sa.UUID(), nullable=False),
        sa.Column("store_id", sa.UUID(), nullable=False),
        sa.Column("on_hand", sa.BigInteger(), nullable=False),
        sa.Column("held", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["store_id", "variant_id"],
            ["catalog.variants.store_id", "catalog.variants.id"],
            name=op.f("fk_stock_levels_store_id_variant_id_variants"),
        ),
        sa.PrimaryKeyConstraint("variant_id", name=op.f("pk_stock_levels")),
        schema=SCHEMA,
    )
    op.create_index("ix_stock_levels_store_id", "stock_levels", ["store_id"], schema=SCHEMA)


def upgrade() -> None:
    op.execute(f"CREATE SCHEMA {SCHEMA}")
    op.execute(f"REVOKE ALL ON SCHEMA {SCHEMA} FROM PUBLIC")
    op.execute(f"GRANT USAGE ON SCHEMA {SCHEMA} TO {RUNTIME_ROLES}")
    create_movements()
    create_lines_and_levels()
    for table in ("movements", "movement_lines", "stock_levels"):
        op.execute(f"ALTER TABLE {SCHEMA}.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {SCHEMA}.{table} FORCE ROW LEVEL SECURITY")
    for policy in POLICIES:
        op.execute(policy_sql(*policy))


def downgrade() -> None:
    op.execute(f"DROP SCHEMA {SCHEMA} CASCADE")
