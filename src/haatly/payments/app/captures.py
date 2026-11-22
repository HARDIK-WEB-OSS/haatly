from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum

from haatly.inventory.kernel import IntentApplying
from haatly.ledger.kernel import record_intent
from haatly.ordering.kernel import CaptureOutcome, Ordering, apply_all
from haatly.payments.app.ports import PaymentProvider, PaymentsUnitOfWorkFactory, found
from haatly.payments.domain.money import capture_intent, fee_of
from haatly.platform.kernel import SYSTEM, Clock, IdSource, Job, PeriodicTask

POLL_JOB = "payments.poll"
POLL_AFTER = timedelta(minutes=2)
POLL_UNTIL = timedelta(hours=24)
POLL_BATCH = 100
CAPTURED = "captured"


class CaptureResult(StrEnum):
    UNKNOWN_ORDER = "unknown_order"
    ALREADY_RECORDED = "already_recorded"
    PAID = "paid"
    REFUNDING = "refunding"


RESULTS = {
    CaptureOutcome.PAY: CaptureResult.PAID,
    CaptureOutcome.REFUND: CaptureResult.REFUNDING,
    CaptureOutcome.ALREADY_DONE: CaptureResult.ALREADY_RECORDED,
}


def poll_task(every: timedelta) -> PeriodicTask:
    return PeriodicTask(name=POLL_JOB, every=every, kind=POLL_JOB)


@dataclass
class Captures:
    uow_factory: PaymentsUnitOfWorkFactory
    ordering: Ordering
    applier: IntentApplying
    clock: Clock
    ids: IdSource
    backstop: timedelta = timedelta(seconds=30)

    async def record(
        self, provider_order_id: str, provider_payment_id: str, amount_paise: int
    ) -> CaptureResult:
        async with self.uow_factory(SYSTEM) as uow:
            routed = await uow.payments.by_provider_order(provider_order_id)
        if routed is None:
            return CaptureResult.UNKNOWN_ORDER
        context = routed.placer.context
        async with self.uow_factory(context) as uow:
            order = found(await uow.orders.get(routed.order_id))
            now = self.clock.now()
            fee = fee_of(amount_paise, order.platform_fee_bps)
            captured = await uow.payments.captured(
                routed.id, provider_payment_id, amount_paise, fee, now
            )
            if not captured:
                return CaptureResult.ALREADY_RECORDED
            legs = capture_intent(routed.id, routed.store_id, amount_paise, fee)
            money = await record_intent(uow, self.ids, self.clock, legs, self.backstop)
            outcome, changed = await self.ordering.capture(uow, order, amount_paise)
        await apply_all(self.applier, (*changed.intents, money), routed.placer)
        return RESULTS[outcome]


@dataclass
class Poller:
    uow_factory: PaymentsUnitOfWorkFactory
    provider: PaymentProvider
    captures: Captures
    clock: Clock

    async def poll(self, _: Job) -> None:
        now = self.clock.now()
        async with self.uow_factory(SYSTEM) as uow:
            waiting = await uow.payments.awaiting(now - POLL_UNTIL, now - POLL_AFTER, POLL_BATCH)
        for payment in waiting:
            for attempt in await self.provider.order_payments(found(payment.provider_order_id)):
                if attempt.status == CAPTURED:
                    await self.captures.record(attempt.order_id, attempt.id, attempt.amount_paise)
