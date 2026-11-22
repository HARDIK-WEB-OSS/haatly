import contextlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from haatly.inventory.kernel import IntentApplying
from haatly.ledger.kernel import Intent, LedgerUnavailableError, record_intent
from haatly.ordering.kernel import (
    Ordering,
    OrderStatus,
    Placer,
    placer_from,
    placer_payload,
)
from haatly.payments.app.ports import (
    PaymentProvider,
    PaymentRecords,
    PaymentsUnitOfWork,
    PaymentsUnitOfWorkFactory,
    ProviderRefund,
    Refund,
    ReturnStatus,
    found,
)
from haatly.payments.domain.model import OPEN_REFUNDS, PaymentStatus, RefundStatus
from haatly.payments.domain.money import refund_intent, refund_split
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
FULL = "full"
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
        dedupe_key=f"{START_REFUND_JOB}:{payment.order_id}:{FULL}",
    )
    await enqueue_job(uow, ids, clock, job)


@dataclass(frozen=True)
class RefundAsk:
    order_id: UUID
    reason: str
    request_key: str = FULL
    amount_paise: int | None = None


def committed(refunds: Sequence[Refund]) -> int:
    return sum(r.amount_paise for r in refunds if r.status is not RefundStatus.FAILED)


@dataclass
class Refunds:
    uow_factory: PaymentsUnitOfWorkFactory
    ordering: Ordering
    provider: PaymentProvider
    ids: IdSource
    clock: Clock
    applier: IntentApplying
    backstop: timedelta = timedelta(seconds=30)

    async def start(self, job: Job) -> None:
        placer = placer_from(job.payload)
        order_id = UUID(str(job.payload["order_id"]))
        wanted = job.payload.get("amount_paise")
        request = RefundAsk(
            order_id,
            str(job.payload["reason"]),
            str(job.payload.get("request_key") or FULL),
            None if wanted is None else int(str(wanted)),
        )
        refund = await self.requested(placer, request)
        if refund is not None and refund.status in OPEN_REFUNDS:
            await self.submit(placer.context, refund)

    async def requested(self, placer: Placer, ask: "RefundAsk") -> Refund | None:
        async with self.uow_factory(placer.context) as uow:
            payment = await uow.payments.for_order(ask.order_id)
            if payment is None or payment.captured_paise is None:
                return None
            existing = await uow.refunds.for_key(payment.id, ask.request_key)
            if existing is not None:
                return existing
            refunds = await uow.refunds.for_payment(payment.id)
            remaining = payment.captured_paise - committed(refunds)
            amount = remaining if ask.amount_paise is None else min(ask.amount_paise, remaining)
            if amount <= 0:
                return None
            refund = Refund(
                id=self.ids.new_id(),
                payment_id=payment.id,
                order_id=payment.order_id,
                store_id=payment.store_id,
                amount_paise=amount,
                reason=ask.reason,
                status=RefundStatus.REQUESTED,
                request_key=ask.request_key,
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
        money = None
        async with self.uow_factory(context) as uow:
            refund = found(await uow.refunds.get(refund_id))
            if not await uow.refunds.settle(refund_id, status, reason, self.clock.now()):
                return
            if status is RefundStatus.PROCESSED:
                money = await self.post_legs(uow, refund)
                await self.refund_order_when_whole(uow, refund)
        if money is not None:
            with contextlib.suppress(LedgerUnavailableError):
                await self.applier.apply(money.id, context)

    async def post_legs(self, uow: PaymentsUnitOfWork, refund: Refund) -> Intent:
        payment = found(await uow.payments.get(refund.payment_id))
        earlier = [
            other
            for other in await uow.refunds.for_payment(payment.id)
            if other.status is RefundStatus.PROCESSED and other.id != refund.id
        ]
        split = refund_split(
            found(payment.captured_paise),
            payment.fee_paise or 0,
            sum(other.amount_paise for other in earlier),
            sum(other.fee_paise or 0 for other in earlier),
            refund.amount_paise,
        )
        await uow.refunds.record_fee(refund.id, split.fee, self.clock.now())
        legs = refund_intent(refund.id, refund.store_id, split)
        return await record_intent(uow, self.ids, self.clock, legs, self.backstop)

    async def refund_order_when_whole(self, uow: PaymentsUnitOfWork, refund: Refund) -> None:
        payment = found(await uow.payments.get(refund.payment_id))
        order = found(await uow.orders.get(refund.order_id))
        refunds = await uow.refunds.for_payment(payment.id)
        processed = sum(r.amount_paise for r in refunds if r.status is RefundStatus.PROCESSED)
        whole = processed == payment.captured_paise
        if order.status is OrderStatus.REFUND_PENDING and whole:
            await self.ordering.change(uow, order, OrderStatus.REFUNDED)
            returned = await uow.returns.for_order(order.id)
            if returned is not None:
                now = self.clock.now()
                await uow.returns.move(
                    returned.id, ReturnStatus.RECEIVED, ReturnStatus.REFUNDED, now
                )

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
