from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "payments"
RUNTIME_ROLES = "haatly_app, haatly_ops"
IS_SYSTEM = "platform.actor_role() = 'system'"
PLACER = (
    "buyer_user_id = platform.actor_user_id() AND placed_by_role = platform.actor_role() "
    "AND placed_by_store_id IS NOT DISTINCT FROM platform.actor_store_id()"
)
SELLER = "platform.actor_role() = 'seller' AND store_id = platform.actor_store_id()"
ADMIN = "platform.actor_role() = 'admin'"
PAYMENT_VISIBLE = "EXISTS (SELECT 1 FROM payments.payments AS parent WHERE parent.id = payment_id)"
PAYMENT_OWNED = (
    "EXISTS (SELECT 1 FROM payments.payments AS parent WHERE parent.id = payment_id "
    "AND parent.buyer_user_id = platform.actor_user_id() "
    "AND parent.placed_by_role = platform.actor_role() "
    "AND parent.placed_by_store_id IS NOT DISTINCT FROM platform.actor_store_id())"
)
POLICIES = (
    ("payments_system", "payments", "ALL", IS_SYSTEM, IS_SYSTEM),
    ("payments_placer_read", "payments", "SELECT", PLACER, None),
    ("payments_placer_open", "payments", "INSERT", None, PLACER),
    ("payments_placer_update", "payments", "UPDATE", PLACER, PLACER),
    ("payments_seller_read", "payments", "SELECT", SELLER, None),
    ("payments_admin_read", "payments", "SELECT", ADMIN, None),
    ("refunds_system", "refunds", "ALL", IS_SYSTEM, IS_SYSTEM),
    ("refunds_read", "refunds", "SELECT", PAYMENT_VISIBLE, None),
    ("refunds_owner_request", "refunds", "INSERT", None, PAYMENT_OWNED),
    ("refunds_owner_update", "refunds", "UPDATE", PAYMENT_OWNED, PAYMENT_OWNED),
    ("webhook_inbox_system", "webhook_inbox", "ALL", IS_SYSTEM, IS_SYSTEM),
)


def policy_sql(name: str, table: str, command: str, using: str | None, check: str | None) -> str:
    using_clause = "" if using is None else f" USING ({using})"
    check_clause = "" if check is None else f" WITH CHECK ({check})"
    return f"CREATE POLICY {name} ON {SCHEMA}.{table} FOR {command}{using_clause}{check_clause}"


def stamp(name: str, nullable: bool = False) -> sa.Column[datetime]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def create_payments() -> None:
    op.create_table(
        "payments",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("order_id", sa.UUID(), nullable=False),
        sa.Column("store_id", sa.UUID(), nullable=False),
        sa.Column("buyer_user_id", sa.UUID(), nullable=False),
        sa.Column("placed_by_role", sa.Text(), nullable=False),
        sa.Column("placed_by_store_id", sa.UUID(), nullable=True),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("provider_order_id", sa.Text(), nullable=True),
        sa.Column("provider_payment_id", sa.Text(), nullable=True),
        sa.Column("captured_paise", sa.BigInteger(), nullable=True),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        stamp("created_at"),
        stamp("updated_at"),
        sa.CheckConstraint(
            "status IN ('awaiting_provider_order', 'awaiting_payment', 'captured', 'failed')",
            name=op.f("ck_payments_status_known"),
        ),
        sa.CheckConstraint("amount_paise > 0", name=op.f("ck_payments_amount_positive")),
        sa.CheckConstraint(
            "captured_paise IS NULL OR captured_paise > 0",
            name=op.f("ck_payments_captured_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["store_id", "order_id"],
            ["ordering.orders.store_id", "ordering.orders.id"],
            name=op.f("fk_payments_store_id_order_id_orders"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_payments")),
        sa.UniqueConstraint("order_id", name=op.f("uq_payments_order_id")),
        sa.UniqueConstraint("provider_order_id", name=op.f("uq_payments_provider_order_id")),
        sa.UniqueConstraint("provider_payment_id", name=op.f("uq_payments_provider_payment_id")),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_payments_status_created_at", "payments", ["status", "created_at"], schema=SCHEMA
    )


def create_refunds() -> None:
    op.create_table(
        "refunds",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("payment_id", sa.UUID(), nullable=False),
        sa.Column("order_id", sa.UUID(), nullable=False),
        sa.Column("store_id", sa.UUID(), nullable=False),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("provider_refund_id", sa.Text(), nullable=True),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        stamp("created_at"),
        stamp("updated_at"),
        sa.CheckConstraint(
            "status IN ('requested', 'submitted', 'processed', 'failed')",
            name=op.f("ck_refunds_status_known"),
        ),
        sa.CheckConstraint("amount_paise > 0", name=op.f("ck_refunds_amount_positive")),
        sa.ForeignKeyConstraint(
            ["payment_id"], ["payments.payments.id"], name=op.f("fk_refunds_payment_id_payments")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_refunds")),
        sa.UniqueConstraint("provider_refund_id", name=op.f("uq_refunds_provider_refund_id")),
        schema=SCHEMA,
    )
    op.create_index("ix_refunds_payment_id", "refunds", ["payment_id"], schema=SCHEMA)


def create_inbox() -> None:
    op.create_table(
        "webhook_inbox",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("event_key", sa.Text(), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=True),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        stamp("received_at"),
        stamp("processed_at", nullable=True),
        sa.CheckConstraint(
            "status IN ('received', 'processed', 'ignored', 'dead_lettered')",
            name=op.f("ck_webhook_inbox_status_known"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_webhook_inbox")),
        sa.UniqueConstraint("event_key", name=op.f("uq_webhook_inbox_event_key")),
        schema=SCHEMA,
    )


def secure() -> None:
    for table in ("payments", "refunds", "webhook_inbox"):
        op.execute(f"ALTER TABLE {SCHEMA}.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {SCHEMA}.{table} FORCE ROW LEVEL SECURITY")
    for policy in POLICIES:
        op.execute(policy_sql(*policy))
    op.execute("REVOKE UPDATE, DELETE ON payments.payments, payments.refunds FROM haatly_app")
    op.execute(
        "GRANT UPDATE (status, provider_order_id, provider_payment_id, captured_paise, "
        "failure_reason, updated_at) ON payments.payments TO haatly_app"
    )
    op.execute(
        "GRANT UPDATE (status, provider_refund_id, failure_reason, updated_at) "
        "ON payments.refunds TO haatly_app"
    )


def upgrade() -> None:
    op.execute(f"CREATE SCHEMA {SCHEMA}")
    op.execute(f"REVOKE ALL ON SCHEMA {SCHEMA} FROM PUBLIC")
    op.execute(f"GRANT USAGE ON SCHEMA {SCHEMA} TO {RUNTIME_ROLES}")
    create_payments()
    create_refunds()
    create_inbox()
    secure()


def downgrade() -> None:
    op.execute(f"DROP SCHEMA {SCHEMA} CASCADE")
