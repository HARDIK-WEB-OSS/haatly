from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RUNTIME_ROLES = "haatly_app, haatly_ops"
IS_SYSTEM = "platform.actor_role() = 'system'"
SELLER = "platform.actor_role() = 'seller' AND store_id = platform.actor_store_id()"
ADMIN = "platform.actor_role() = 'admin'"
PAYOUT_POLICIES = (
    ("payouts_system", "payouts", "ALL", IS_SYSTEM, IS_SYSTEM),
    ("payouts_seller_read", "payouts", "SELECT", SELLER, None),
    ("payouts_seller_create", "payouts", "INSERT", None, SELLER),
    ("payouts_seller_update", "payouts", "UPDATE", SELLER, SELLER),
    ("payouts_admin_read", "payouts", "SELECT", ADMIN, None),
    ("payout_items_system", "payout_items", "ALL", IS_SYSTEM, IS_SYSTEM),
    ("payout_items_seller_read", "payout_items", "SELECT", SELLER, None),
    ("payout_items_seller_create", "payout_items", "INSERT", None, SELLER),
)


def stamp(name: str, nullable: bool = False) -> sa.Column[datetime]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def policy(table: str, name: str, command: str, using: str | None, check: str | None) -> str:
    using_clause = "" if using is None else f" USING ({using})"
    check_clause = "" if check is None else f" WITH CHECK ({check})"
    return f"CREATE POLICY {name} ON {table} FOR {command}{using_clause}{check_clause}"


def create_payouts() -> None:
    op.create_table(
        "payouts",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("store_id", sa.UUID(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.Column("provider_payout_id", sa.Text(), nullable=True),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        stamp("created_at"),
        stamp("updated_at"),
        sa.CheckConstraint(
            "status IN ('created', 'submitted', 'paid', 'failed', 'empty')",
            name=op.f("ck_payouts_status_known"),
        ),
        sa.CheckConstraint("amount_paise >= 0", name=op.f("ck_payouts_amount_not_negative")),
        sa.ForeignKeyConstraint(
            ["store_id"], ["stores.stores.id"], name=op.f("fk_payouts_store_id_stores")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_payouts")),
        sa.UniqueConstraint("store_id", "id", name=op.f("uq_payouts_store_id_id")),
        schema="payouts",
    )
    op.create_table(
        "payout_items",
        sa.Column("order_id", sa.UUID(), nullable=False),
        sa.Column("payout_id", sa.UUID(), nullable=False),
        sa.Column("store_id", sa.UUID(), nullable=False),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("amount_paise >= 0", name=op.f("ck_payout_items_amount_not_negative")),
        sa.ForeignKeyConstraint(
            ["store_id", "payout_id"],
            ["payouts.payouts.store_id", "payouts.payouts.id"],
            name=op.f("fk_payout_items_store_id_payout_id_payouts"),
        ),
        sa.ForeignKeyConstraint(
            ["store_id", "order_id"],
            ["ordering.orders.store_id", "ordering.orders.id"],
            name=op.f("fk_payout_items_store_id_order_id_orders"),
        ),
        sa.PrimaryKeyConstraint("order_id", name=op.f("pk_payout_items")),
        schema="payouts",
    )
    op.create_index("ix_payout_items_payout_id", "payout_items", ["payout_id"], schema="payouts")


def create_exceptions() -> None:
    op.create_table(
        "exceptions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("reference", sa.Text(), nullable=False),
        sa.Column("expected_paise", sa.BigInteger(), nullable=False),
        sa.Column("actual_paise", sa.BigInteger(), nullable=False),
        sa.Column("details", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        stamp("first_seen_at"),
        stamp("last_seen_at"),
        sa.CheckConstraint(
            "status IN ('open', 'resolved')", name=op.f("ck_exceptions_status_known")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_exceptions")),
        sa.UniqueConstraint("kind", "reference", name=op.f("uq_exceptions_kind_reference")),
        schema="reconciliation",
    )


def upgrade() -> None:
    for schema in ("payouts", "reconciliation"):
        op.execute(f"CREATE SCHEMA {schema}")
        op.execute(f"REVOKE ALL ON SCHEMA {schema} FROM PUBLIC")
        op.execute(f"GRANT USAGE ON SCHEMA {schema} TO {RUNTIME_ROLES}")
    create_payouts()
    create_exceptions()
    for table in ("payouts.payouts", "payouts.payout_items", "reconciliation.exceptions"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    for name, table, command, using, check in PAYOUT_POLICIES:
        op.execute(policy(f"payouts.{table}", name, command, using, check))
    op.execute(
        policy("reconciliation.exceptions", "exceptions_system", "ALL", IS_SYSTEM, IS_SYSTEM)
    )
    op.execute(policy("reconciliation.exceptions", "exceptions_admin_read", "SELECT", ADMIN, None))
    op.execute("REVOKE UPDATE, DELETE ON payouts.payouts, payouts.payout_items FROM haatly_app")
    op.execute(
        "GRANT UPDATE (status, provider_payout_id, failure_reason, updated_at) "
        "ON payouts.payouts TO haatly_app"
    )


def downgrade() -> None:
    op.execute("DROP SCHEMA reconciliation CASCADE")
    op.execute("DROP SCHEMA payouts CASCADE")
