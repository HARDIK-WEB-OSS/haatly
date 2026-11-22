from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID

from haatly.ordering.public import ordering_metadata
from haatly.platform.public import module_metadata

SCHEMA = "payments"
metadata = module_metadata(SCHEMA)
orders = ordering_metadata.tables["ordering.orders"]


def stamp(name: str, *, nullable: bool = False) -> Column[datetime]:
    return Column(name, DateTime(timezone=True), nullable=nullable)


payments = Table(
    "payments",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("order_id", UUID(as_uuid=True), nullable=False),
    Column("store_id", UUID(as_uuid=True), nullable=False),
    Column("buyer_user_id", UUID(as_uuid=True), nullable=False),
    Column("placed_by_role", Text, nullable=False),
    Column("placed_by_store_id", UUID(as_uuid=True), nullable=True),
    Column("amount_paise", BigInteger, nullable=False),
    Column("status", Text, nullable=False),
    Column("provider_order_id", Text, nullable=True),
    Column("provider_payment_id", Text, nullable=True),
    Column("captured_paise", BigInteger, nullable=True),
    Column("failure_reason", Text, nullable=True),
    stamp("created_at"),
    stamp("updated_at"),
    CheckConstraint(
        "status IN ('awaiting_provider_order', 'awaiting_payment', 'captured', 'failed')",
        name="status_known",
    ),
    CheckConstraint("amount_paise > 0", name="amount_positive"),
    CheckConstraint("captured_paise IS NULL OR captured_paise > 0", name="captured_positive"),
    ForeignKeyConstraint(["store_id", "order_id"], [orders.c.store_id, orders.c.id]),
    UniqueConstraint("order_id"),
    UniqueConstraint("provider_order_id"),
    UniqueConstraint("provider_payment_id"),
    Index("ix_payments_status_created_at", "status", "created_at"),
)

refunds = Table(
    "refunds",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("payment_id", UUID(as_uuid=True), nullable=False),
    Column("order_id", UUID(as_uuid=True), nullable=False),
    Column("store_id", UUID(as_uuid=True), nullable=False),
    Column("amount_paise", BigInteger, nullable=False),
    Column("reason", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column("provider_refund_id", Text, nullable=True),
    Column("failure_reason", Text, nullable=True),
    stamp("created_at"),
    stamp("updated_at"),
    CheckConstraint(
        "status IN ('requested', 'submitted', 'processed', 'failed')", name="status_known"
    ),
    CheckConstraint("amount_paise > 0", name="amount_positive"),
    ForeignKeyConstraint(["payment_id"], [payments.c.id]),
    UniqueConstraint("provider_refund_id"),
    Index("ix_refunds_payment_id", "payment_id"),
)

webhook_inbox = Table(
    "webhook_inbox",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("event_key", Text, nullable=False),
    Column("event_type", Text, nullable=True),
    Column("payload", JSONB, nullable=False),
    Column("status", Text, nullable=False),
    Column("error", Text, nullable=True),
    stamp("received_at"),
    stamp("processed_at", nullable=True),
    CheckConstraint(
        "status IN ('received', 'processed', 'ignored', 'dead_lettered')", name="status_known"
    ),
    UniqueConstraint("event_key"),
)
