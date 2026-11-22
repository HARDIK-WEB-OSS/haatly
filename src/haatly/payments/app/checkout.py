import contextlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from uuid import UUID

from haatly.inventory.kernel import IntentApplying
from haatly.ledger.kernel import IntentStatus, LedgerUnavailableError
from haatly.ordering.kernel import (
    CheckoutLine,
    Delivery,
    Order,
    Ordering,
    OrderStatus,
    Placer,
    placer_from,
    placer_payload,
)
from haatly.payments.app.ports import (
    Payment,
    PaymentProvider,
    PaymentsUnitOfWorkFactory,
    ProviderMismatchError,
    ProviderOrder,
    ProviderRejectedError,
    ProviderUnavailableError,
    found,
)
from haatly.payments.domain.model import PaymentStatus
from haatly.platform.kernel import Clock, IdSource, Job, NewJob, TenantContext, enqueue_job

OPEN_PROVIDER_ORDER_JOB = "payments.open_provider_order"


class CheckoutOutcome(StrEnum):
    PLACED = "placed"
    OUT_OF_STOCK = "out_of_stock"
    LEDGER_PENDING = "ledger_pending"


@dataclass(frozen=True)
class CheckoutResult:
    outcome: CheckoutOutcome
    order: Order
    payment: Payment


def open_job(payment: Payment, delay: timedelta) -> NewJob:
    return NewJob(
        kind=OPEN_PROVIDER_ORDER_JOB,
        payload={"payment_id": str(payment.id), **placer_payload(payment.placer)},
        dedupe_key=f"{OPEN_PROVIDER_ORDER_JOB}:{payment.id}",
        delay=delay,
    )


@dataclass
class Checkout:
    uow_factory: PaymentsUnitOfWorkFactory
    ordering: Ordering
    applier: IntentApplying
    provider: PaymentProvider
    ids: IdSource
    clock: Clock
    retry_delay: timedelta = timedelta(seconds=15)

    async def start(
        self,
        context: TenantContext,
        store_id: UUID,
        lines: Sequence[CheckoutLine],
        delivery: Delivery,
    ) -> CheckoutResult:
        async with self.uow_factory(context) as uow:
            placed = await self.ordering.place(uow, store_id, lines, delivery)
            payment = self.payment_for(placed.order)
            await uow.payments.add(payment, self.clock.now())
            await enqueue_job(uow, self.ids, self.clock, open_job(payment, self.retry_delay))
        try:
            status = await self.applier.apply(placed.hold.id, context)
        except LedgerUnavailableError:
            return CheckoutResult(CheckoutOutcome.LEDGER_PENDING, placed.order, payment)
        if status is IntentStatus.REJECTED:
            return await self.out_of_stock(context, placed.order, payment)
        if status is not IntentStatus.APPLIED:
            return CheckoutResult(CheckoutOutcome.LEDGER_PENDING, placed.order, payment)
        with contextlib.suppress(
            ProviderUnavailableError, ProviderRejectedError, ProviderMismatchError
        ):
            payment = await self.open_provider_order(context, payment.id, first_attempt=True)
        return CheckoutResult(CheckoutOutcome.PLACED, placed.order, payment)

    def payment_for(self, order: Order) -> Payment:
        return Payment(
            id=self.ids.new_id(),
            order_id=order.id,
            store_id=order.store_id,
            placer=order.placer,
            amount_paise=order.total_paise,
            status=PaymentStatus.AWAITING_PROVIDER_ORDER,
            created_at=self.clock.now(),
        )

    async def out_of_stock(
        self, context: TenantContext, order: Order, payment: Payment
    ) -> CheckoutResult:
        async with self.uow_factory(context) as uow:
            current = await uow.orders.get(order.id)
            if current is not None and current.status is OrderStatus.PENDING_PAYMENT:
                await self.ordering.change(uow, current, OrderStatus.CANCELLED, "out_of_stock")
            await uow.payments.failed(payment.id, "out_of_stock", self.clock.now())
            order = found(await uow.orders.get(order.id))
            payment = found(await uow.payments.get(payment.id))
        return CheckoutResult(CheckoutOutcome.OUT_OF_STOCK, order, payment)

    async def open_provider_order(
        self, context: TenantContext, payment_id: UUID, *, first_attempt: bool
    ) -> Payment:
        async with self.uow_factory(context) as uow:
            payment = found(await uow.payments.get(payment_id))
            order = found(await uow.orders.get(payment.order_id))
        if payment.status is not PaymentStatus.AWAITING_PROVIDER_ORDER:
            return payment
        if order.status is not OrderStatus.PENDING_PAYMENT:
            return await self.close(context, payment, "order_closed")
        provider_order = await self.provider_order(payment, first_attempt=first_attempt)
        async with self.uow_factory(context) as uow:
            await uow.payments.opened(payment.id, provider_order.id, self.clock.now())
            return found(await uow.payments.get(payment.id))

    async def provider_order(self, payment: Payment, *, first_attempt: bool) -> ProviderOrder:
        receipt = str(payment.id)
        existing = None if first_attempt else await self.provider.order_by_receipt(receipt)
        provider_order = existing or await self.provider.create_order(payment.amount_paise, receipt)
        if provider_order.amount_paise != payment.amount_paise or provider_order.receipt != receipt:
            raise ProviderMismatchError(f"provider order {provider_order.id} does not match")
        return provider_order

    async def close(self, context: TenantContext, payment: Payment, reason: str) -> Payment:
        async with self.uow_factory(context) as uow:
            await uow.payments.failed(payment.id, reason, self.clock.now())
            return found(await uow.payments.get(payment.id))

    async def open_from_job(self, job: Job) -> None:
        placer: Placer = placer_from(job.payload)
        await self.open_provider_order(
            placer.context, UUID(str(job.payload["payment_id"])), first_attempt=False
        )
