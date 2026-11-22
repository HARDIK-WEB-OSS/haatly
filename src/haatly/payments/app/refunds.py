from dataclasses import dataclass
from uuid import UUID

from haatly.ordering.kernel import Ordering, OrderStatus, Placer, placer_from, placer_payload
from haatly.payments.app.ports import (
    PaymentProvider,
    PaymentRecords,
    PaymentsUnitOfWork,
    PaymentsUnitOfWorkFactory,
    ProviderRefund,
    Refund,
    found,
)
from haatly.payments.domain.model import OPEN_REFUNDS, PaymentStatus, RefundStatus
from haatly.platform.kernel import (
    SYSTEM,
    Clock,
    IdSource,
    Job,
    JsonObject,
    NewJob,
    TenantContext,
    UnitOfWork,
    enqueue_job,
)

START_REFUND_JOB = "payments.start_refund"
PROCESSED = "processed"
FAILED = "failed"


async def on_order_changed(
    records: PaymentRecords, uow: UnitOfWork, ids: IdSource, clock: Clock, payload: JsonObject
) -> None:
    if payload["to"] != OrderStatus.REFUND_PENDING.value:
        return
    payment = await records.payments.for_order(UUID(str(payload["order_id"])))
    if payment is None or payment.status is not PaymentStatus.CAPTURED:
        return
    job = NewJob(
        kind=START_REFUND_JOB,
        payload={
            "order_id": str(payment.order_id),
            "reason": str(payload.get("reason") or "refund"),
            **placer_payload(payment.placer),
        },
        dedupe_key=f"{START_REFUND_JOB}:{payment.order_id}",
    )
    await enqueue_job(uow, ids, clock, job)


@dataclass
class Refunds:
    uow_factory: PaymentsUnitOfWorkFactory
    ordering: Ordering
    provider: PaymentProvider
    ids: IdSource
    clock: Clock

    async def start(self, job: Job) -> None:
        placer = placer_from(job.payload)
        order_id = UUID(str(job.payload["order_id"]))
        refund = await self.requested(placer, order_id, str(job.payload["reason"]))
        if refund is not None and refund.status in OPEN_REFUNDS:
            await self.submit(placer.context, refund)

    async def requested(self, placer: Placer, order_id: UUID, reason: str) -> Refund | None:
        async with self.uow_factory(placer.context) as uow:
            payment = await uow.payments.for_order(order_id)
            if payment is None or payment.captured_paise is None:
                return None
            existing = await uow.refunds.for_payment(payment.id)
            if existing:
                return existing[0]
            refund = Refund(
                id=self.ids.new_id(),
                payment_id=payment.id,
                order_id=payment.order_id,
                store_id=payment.store_id,
                amount_paise=payment.captured_paise,
                reason=reason,
                status=RefundStatus.REQUESTED,
            )
            await uow.refunds.add(refund, self.clock.now())
            return refund

    async def submit(self, context: TenantContext, refund: Refund) -> None:
        async with self.uow_factory(context) as uow:
            payment = found(await uow.payments.get(refund.payment_id))
        sent = await self.provider_refund(found(payment.provider_payment_id), refund)
        async with self.uow_factory(context) as uow:
            await uow.refunds.submitted(refund.id, sent.id, self.clock.now())
        if sent.status in (PROCESSED, FAILED):
            await self.settle(context, refund.id, sent.status, None)

    async def provider_refund(self, provider_payment_id: str, refund: Refund) -> ProviderRefund:
        receipt = str(refund.id)
        for known in await self.provider.payment_refunds(provider_payment_id):
            if known.receipt == receipt:
                return known
        return await self.provider.create_refund(provider_payment_id, refund.amount_paise, receipt)

    async def settle(
        self, context: TenantContext, refund_id: UUID, outcome: str, reason: str | None
    ) -> None:
        status = RefundStatus.PROCESSED if outcome == PROCESSED else RefundStatus.FAILED
        async with self.uow_factory(context) as uow:
            refund = found(await uow.refunds.get(refund_id))
            if not await uow.refunds.settle(refund_id, status, reason, self.clock.now()):
                return
            if status is RefundStatus.PROCESSED:
                await self.refund_order_when_whole(uow, refund)

    async def refund_order_when_whole(self, uow: PaymentsUnitOfWork, refund: Refund) -> None:
        payment = found(await uow.payments.get(refund.payment_id))
        order = found(await uow.orders.get(refund.order_id))
        refunds = await uow.refunds.for_payment(payment.id)
        processed = sum(r.amount_paise for r in refunds if r.status is RefundStatus.PROCESSED)
        whole = processed == payment.captured_paise
        if order.status is OrderStatus.REFUND_PENDING and whole:
            await self.ordering.change(uow, order, OrderStatus.REFUNDED)

    async def settle_from_provider(self, provider_refund: ProviderRefund) -> bool:
        async with self.uow_factory(SYSTEM) as uow:
            refund = await self.routed(uow, provider_refund)
            payment = None if refund is None else found(await uow.payments.get(refund.payment_id))
        if refund is None or payment is None:
            return False
        reason = None if provider_refund.status == PROCESSED else "provider_failed"
        await self.settle(payment.placer.context, refund.id, provider_refund.status, reason)
        return True

    async def routed(
        self, uow: PaymentsUnitOfWork, provider_refund: ProviderRefund
    ) -> Refund | None:
        found = await uow.refunds.by_provider_id(provider_refund.id)
        if found is not None or provider_refund.receipt is None:
            return found
        try:
            return await uow.refunds.get(UUID(provider_refund.receipt))
        except ValueError:
            return None
