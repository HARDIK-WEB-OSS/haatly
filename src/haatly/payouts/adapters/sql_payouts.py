from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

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
    func,
    insert,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from haatly.ordering.public import ordering_metadata
from haatly.payments.public import SqlPaymentsUnitOfWork
from haatly.payouts.app.ports import Payout, PayoutRecord
from haatly.payouts.domain.model import OrderEarning, PayoutStatus
from haatly.platform.public import TenantContext, module_metadata
from haatly.stores.public import stores_metadata

metadata = module_metadata("payouts")
orders = ordering_metadata.tables["ordering.orders"]
stores = stores_metadata.tables["stores.stores"]
HELD = (PayoutStatus.CREATED.value, PayoutStatus.SUBMITTED.value, PayoutStatus.PAID.value)

payouts = Table(
    "payouts",
    metadata,
    Column("id", PgUUID(as_uuid=True), primary_key=True),
    Column("store_id", PgUUID(as_uuid=True), nullable=False),
    Column("status", Text, nullable=False),
    Column("amount_paise", BigInteger, nullable=False),
    Column("provider_payout_id", Text, nullable=True),
    Column("failure_reason", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    CheckConstraint(
        "status IN ('created', 'submitted', 'paid', 'failed', 'empty')", name="status_known"
    ),
    CheckConstraint("amount_paise >= 0", name="amount_not_negative"),
    ForeignKeyConstraint(["store_id"], [stores.c.id]),
    UniqueConstraint("store_id", "id"),
)

payout_items = Table(
    "payout_items",
    metadata,
    Column("order_id", PgUUID(as_uuid=True), primary_key=True),
    Column("payout_id", PgUUID(as_uuid=True), primary_key=True),
    Column("store_id", PgUUID(as_uuid=True), nullable=False),
    Column("amount_paise", BigInteger, nullable=False),
    CheckConstraint("amount_paise >= 0", name="amount_not_negative"),
    ForeignKeyConstraint(["store_id", "payout_id"], [payouts.c.store_id, payouts.c.id]),
    ForeignKeyConstraint(["store_id", "order_id"], [orders.c.store_id, orders.c.id]),
    Index("ix_payout_items_payout_id", "payout_id"),
    Index("ix_payout_items_order_id", "order_id"),
)


class SqlPayoutRepository:
    def __init__(self, connection: AsyncConnection) -> None:
        self.connection = connection

    async def add(self, payout: Payout, earnings: Sequence[OrderEarning], now: datetime) -> None:
        await self.connection.execute(
            insert(payouts).values(
                id=payout.id,
                store_id=payout.store_id,
                status=payout.status.value,
                amount_paise=payout.amount_paise,
                created_at=now,
                updated_at=now,
            )
        )
        await self.connection.execute(
            insert(payout_items),
            [
                {
                    "order_id": earning.order_id,
                    "payout_id": payout.id,
                    "store_id": payout.store_id,
                    "amount_paise": earning.amount_paise,
                }
                for earning in earnings
            ],
        )

    async def paid_orders(self, order_ids: Sequence[UUID]) -> set[UUID]:
        rows = await self.connection.execute(
            select(payout_items.c.order_id)
            .join(payouts, payouts.c.id == payout_items.c.payout_id)
            .where(
                payout_items.c.order_id.in_(order_ids),
                payouts.c.status != PayoutStatus.FAILED.value,
            )
        )
        return {row.order_id for row in rows}

    async def move(
        self,
        payout_id: UUID,
        current: PayoutStatus,
        target: PayoutStatus,
        provider_payout_id: str | None,
        now: datetime,
    ) -> bool:
        result = await self.connection.execute(
            update(payouts)
            .where(payouts.c.id == payout_id, payouts.c.status == current.value)
            .values(status=target.value, provider_payout_id=provider_payout_id, updated_at=now)
        )
        return result.rowcount == 1

    async def store_owner(self, store_id: UUID) -> UUID:
        owner = await self.connection.scalar(select(func.stores.owner_of(store_id)))
        return UUID(str(owner))

    async def for_store(self, store_id: UUID, limit: int) -> Sequence[PayoutRecord]:
        counted = (
            select(func.count()).where(payout_items.c.payout_id == payouts.c.id).scalar_subquery()
        )
        rows = await self.connection.execute(
            select(
                payouts.c.id,
                payouts.c.status,
                payouts.c.amount_paise,
                payouts.c.created_at,
                counted.label("orders"),
            )
            .where(payouts.c.store_id == store_id)
            .order_by(payouts.c.created_at.desc(), payouts.c.id.desc())
            .limit(limit)
        )
        return [
            PayoutRecord(
                row.id, PayoutStatus(row.status), row.amount_paise, row.created_at, row.orders
            )
            for row in rows
        ]

    async def held_for_store(self, store_id: UUID) -> int:
        total = await self.connection.scalar(
            select(func.coalesce(func.sum(payouts.c.amount_paise), 0)).where(
                payouts.c.store_id == store_id, payouts.c.status.in_(HELD)
            )
        )
        return int(total or 0)


class SqlPayoutsUnitOfWork(SqlPaymentsUnitOfWork):
    @property
    def payouts(self) -> SqlPayoutRepository:
        return SqlPayoutRepository(self.connection)


class SqlPayoutsUnitOfWorkFactory:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    def __call__(self, context: TenantContext) -> SqlPayoutsUnitOfWork:
        return SqlPayoutsUnitOfWork(self.engine, context)
