from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from haatly.ordering.public import Placer
from haatly.payments.adapters.tables import (
    payments,
    refunds,
    returns,
    settlements,
    webhook_inbox,
)
from haatly.payments.app.ports import (
    DeadLetter,
    InboxEntry,
    Payment,
    Refund,
    ReturnRequest,
    ReturnStatus,
)
from haatly.payments.domain.model import OPEN_REFUNDS, PaymentStatus, RefundStatus
from haatly.platform.public import ActorRole

AWAITING = (PaymentStatus.AWAITING_PROVIDER_ORDER.value, PaymentStatus.AWAITING_PAYMENT.value)
OPEN = tuple(status.value for status in OPEN_REFUNDS)


def payment_from_row(row: Any) -> Payment:
    return Payment(
        id=row.id,
        order_id=row.order_id,
        store_id=row.store_id,
        placer=Placer(ActorRole(row.placed_by_role), row.buyer_user_id, row.placed_by_store_id),
        amount_paise=row.amount_paise,
        status=PaymentStatus(row.status),
        created_at=row.created_at,
        provider_order_id=row.provider_order_id,
        provider_payment_id=row.provider_payment_id,
        captured_paise=row.captured_paise,
        failure_reason=row.failure_reason,
        fee_paise=row.fee_paise,
    )


def refund_from_row(row: Any) -> Refund:
    return Refund(
        id=row.id,
        payment_id=row.payment_id,
        order_id=row.order_id,
        store_id=row.store_id,
        amount_paise=row.amount_paise,
        reason=row.reason,
        status=RefundStatus(row.status),
        provider_refund_id=row.provider_refund_id,
        request_key=row.request_key,
        return_id=row.return_id,
        fee_paise=row.fee_paise,
    )


class SqlPaymentRepository:
    def __init__(self, connection: AsyncConnection) -> None:
        self.connection = connection

    async def add(self, payment: Payment, now: datetime) -> None:
        await self.connection.execute(
            insert(payments).values(
                id=payment.id,
                order_id=payment.order_id,
                store_id=payment.store_id,
                buyer_user_id=payment.placer.user_id,
                placed_by_role=payment.placer.role.value,
                placed_by_store_id=payment.placer.store_id,
                amount_paise=payment.amount_paise,
                status=payment.status.value,
                created_at=now,
                updated_at=now,
            )
        )

    async def one(self, condition: Any) -> Payment | None:
        row = (await self.connection.execute(select(payments).where(condition))).first()
        return None if row is None else payment_from_row(row)

    async def get(self, payment_id: UUID) -> Payment | None:
        return await self.one(payments.c.id == payment_id)

    async def for_order(self, order_id: UUID) -> Payment | None:
        return await self.one(payments.c.order_id == order_id)

    async def by_provider_order(self, provider_order_id: str) -> Payment | None:
        return await self.one(payments.c.provider_order_id == provider_order_id)

    async def change(self, payment_id: UUID, allowed: Sequence[str], **values: object) -> bool:
        result = await self.connection.execute(
            update(payments)
            .where(payments.c.id == payment_id, payments.c.status.in_(allowed))
            .values(**values)
        )
        return result.rowcount == 1

    async def opened(self, payment_id: UUID, provider_order_id: str, now: datetime) -> bool:
        return await self.change(
            payment_id,
            (PaymentStatus.AWAITING_PROVIDER_ORDER.value,),
            status=PaymentStatus.AWAITING_PAYMENT.value,
            provider_order_id=provider_order_id,
            updated_at=now,
        )

    async def captured(
        self,
        payment_id: UUID,
        provider_payment_id: str,
        amount_paise: int,
        fee_paise: int,
        now: datetime,
    ) -> bool:
        return await self.change(
            payment_id,
            AWAITING,
            status=PaymentStatus.CAPTURED.value,
            provider_payment_id=provider_payment_id,
            captured_paise=amount_paise,
            fee_paise=fee_paise,
            updated_at=now,
        )

    async def failed(self, payment_id: UUID, reason: str, now: datetime) -> bool:
        return await self.change(
            payment_id,
            AWAITING,
            status=PaymentStatus.FAILED.value,
            failure_reason=reason,
            updated_at=now,
        )

    async def by_provider_payment(self, provider_payment_id: str) -> Payment | None:
        return await self.one(payments.c.provider_payment_id == provider_payment_id)

    async def captured_for_store(self, store_id: UUID) -> Sequence[Payment]:
        rows = await self.connection.execute(
            select(payments).where(
                payments.c.store_id == store_id,
                payments.c.status == PaymentStatus.CAPTURED.value,
            )
        )
        return [payment_from_row(row) for row in rows]

    async def stores_with_captures(self, limit: int) -> Sequence[UUID]:
        rows = await self.connection.execute(
            select(payments.c.store_id)
            .where(payments.c.status == PaymentStatus.CAPTURED.value)
            .group_by(payments.c.store_id)
            .order_by(payments.c.store_id)
            .limit(limit)
        )
        return [row.store_id for row in rows]

    async def awaiting(
        self, created_after: datetime, created_before: datetime, limit: int
    ) -> Sequence[Payment]:
        rows = await self.connection.execute(
            select(payments)
            .where(
                payments.c.status == PaymentStatus.AWAITING_PAYMENT.value,
                payments.c.created_at > created_after,
                payments.c.created_at <= created_before,
            )
            .order_by(payments.c.created_at)
            .limit(limit)
        )
        return [payment_from_row(row) for row in rows]


class SqlRefundRepository:
    def __init__(self, connection: AsyncConnection) -> None:
        self.connection = connection

    async def add(self, refund: Refund, now: datetime) -> None:
        await self.connection.execute(
            insert(refunds).values(
                id=refund.id,
                payment_id=refund.payment_id,
                order_id=refund.order_id,
                store_id=refund.store_id,
                amount_paise=refund.amount_paise,
                reason=refund.reason,
                status=refund.status.value,
                request_key=refund.request_key,
                return_id=refund.return_id,
                created_at=now,
                updated_at=now,
            )
        )

    async def get(self, refund_id: UUID) -> Refund | None:
        row = (
            await self.connection.execute(select(refunds).where(refunds.c.id == refund_id))
        ).first()
        return None if row is None else refund_from_row(row)

    async def for_payment(self, payment_id: UUID) -> Sequence[Refund]:
        rows = await self.connection.execute(
            select(refunds).where(refunds.c.payment_id == payment_id).order_by(refunds.c.id)
        )
        return [refund_from_row(row) for row in rows]

    async def by_provider_id(self, provider_refund_id: str) -> Refund | None:
        row = (
            await self.connection.execute(
                select(refunds).where(refunds.c.provider_refund_id == provider_refund_id)
            )
        ).first()
        return None if row is None else refund_from_row(row)

    async def for_key(self, payment_id: UUID, request_key: str) -> Refund | None:
        row = (
            await self.connection.execute(
                select(refunds).where(
                    refunds.c.payment_id == payment_id, refunds.c.request_key == request_key
                )
            )
        ).first()
        return None if row is None else refund_from_row(row)

    async def submitted_before(self, cutoff: datetime, limit: int) -> Sequence[Refund]:
        rows = await self.connection.execute(
            select(refunds)
            .where(refunds.c.status == RefundStatus.SUBMITTED.value, refunds.c.updated_at <= cutoff)
            .order_by(refunds.c.updated_at)
            .limit(limit)
        )
        return [refund_from_row(row) for row in rows]

    async def record_fee(self, refund_id: UUID, fee_paise: int, now: datetime) -> None:
        await self.connection.execute(
            update(refunds)
            .where(refunds.c.id == refund_id)
            .values(fee_paise=fee_paise, updated_at=now)
        )

    async def submitted(self, refund_id: UUID, provider_refund_id: str, now: datetime) -> bool:
        result = await self.connection.execute(
            update(refunds)
            .where(refunds.c.id == refund_id, refunds.c.status == RefundStatus.REQUESTED.value)
            .values(
                status=RefundStatus.SUBMITTED.value,
                provider_refund_id=provider_refund_id,
                updated_at=now,
            )
        )
        return result.rowcount == 1

    async def settle(
        self, refund_id: UUID, status: RefundStatus, reason: str | None, now: datetime
    ) -> bool:
        result = await self.connection.execute(
            update(refunds)
            .where(refunds.c.id == refund_id, refunds.c.status.in_(OPEN))
            .values(status=status.value, failure_reason=reason, updated_at=now)
        )
        return result.rowcount == 1


class SqlInboxRepository:
    def __init__(self, connection: AsyncConnection) -> None:
        self.connection = connection

    async def add(self, entry: InboxEntry, now: datetime) -> bool:
        statement = (
            insert(webhook_inbox)
            .values(
                id=entry.id,
                event_key=entry.event_key,
                payload=dict(entry.payload),
                status=entry.status,
                received_at=now,
            )
            .on_conflict_do_nothing(index_elements=[webhook_inbox.c.event_key])
            .returning(webhook_inbox.c.id)
        )
        return (await self.connection.execute(statement)).first() is not None

    async def get(self, entry_id: UUID) -> InboxEntry | None:
        row = (
            await self.connection.execute(
                select(webhook_inbox).where(webhook_inbox.c.id == entry_id)
            )
        ).first()
        if row is None:
            return None
        return InboxEntry(row.id, row.event_key, row.payload, row.status)

    async def mark(
        self, entry_id: UUID, status: str, event_type: str | None, error: str | None, now: datetime
    ) -> None:
        await self.connection.execute(
            update(webhook_inbox)
            .where(webhook_inbox.c.id == entry_id)
            .values(status=status, event_type=event_type, error=error, processed_at=now)
        )

    async def dead_lettered(self, limit: int) -> Sequence[DeadLetter]:
        rows = await self.connection.execute(
            select(
                webhook_inbox.c.id,
                webhook_inbox.c.event_key,
                webhook_inbox.c.event_type,
                webhook_inbox.c.error,
                webhook_inbox.c.received_at,
            )
            .where(webhook_inbox.c.status == "dead_lettered")
            .order_by(webhook_inbox.c.received_at.desc())
            .limit(limit)
        )
        return [
            DeadLetter(row.id, row.event_key, row.event_type, row.error, row.received_at)
            for row in rows
        ]


def return_from_row(row: Any) -> ReturnRequest:
    return ReturnRequest(
        id=row.id,
        order_id=row.order_id,
        store_id=row.store_id,
        placer=Placer(ActorRole(row.placed_by_role), row.buyer_user_id, row.placed_by_store_id),
        status=ReturnStatus(row.status),
        reason=row.reason,
    )


class SqlReturnRepository:
    def __init__(self, connection: AsyncConnection) -> None:
        self.connection = connection

    async def add(self, request: ReturnRequest, now: datetime) -> None:
        await self.connection.execute(
            insert(returns).values(
                id=request.id,
                order_id=request.order_id,
                store_id=request.store_id,
                buyer_user_id=request.placer.user_id,
                placed_by_role=request.placer.role.value,
                placed_by_store_id=request.placer.store_id,
                status=request.status.value,
                reason=request.reason,
                created_at=now,
                updated_at=now,
            )
        )

    async def one(self, condition: Any) -> ReturnRequest | None:
        row = (await self.connection.execute(select(returns).where(condition))).first()
        return None if row is None else return_from_row(row)

    async def get(self, return_id: UUID) -> ReturnRequest | None:
        return await self.one(returns.c.id == return_id)

    async def for_order(self, order_id: UUID) -> ReturnRequest | None:
        return await self.one(returns.c.order_id == order_id)

    async def move(
        self, return_id: UUID, current: ReturnStatus, target: ReturnStatus, now: datetime
    ) -> bool:
        result = await self.connection.execute(
            update(returns)
            .where(returns.c.id == return_id, returns.c.status == current.value)
            .values(status=target.value, updated_at=now)
        )
        return result.rowcount == 1


class SqlSettlementRepository:
    def __init__(self, connection: AsyncConnection) -> None:
        self.connection = connection

    async def add(
        self, settlement_id: UUID, provider_id: str, net: int, fee: int, now: datetime
    ) -> UUID:
        statement = (
            insert(settlements)
            .values(
                id=settlement_id,
                provider_settlement_id=provider_id,
                net_paise=net,
                fee_paise=fee,
                created_at=now,
            )
            .on_conflict_do_nothing(index_elements=[settlements.c.provider_settlement_id])
        )
        await self.connection.execute(statement)
        existing = await self.connection.scalar(
            select(settlements.c.id).where(settlements.c.provider_settlement_id == provider_id)
        )
        return UUID(str(existing))
