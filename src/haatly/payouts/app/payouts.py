import contextlib
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from haatly.inventory.kernel import IntentApplying
from haatly.ledger.kernel import IntentStatus, LedgerUnavailableError, NewIntent, record_intent
from haatly.payments.kernel import PaymentStatus, RefundStatus
from haatly.payouts.app.ports import (
    Payout,
    PayoutGateway,
    PayoutStatement,
    PayoutsUnitOfWork,
    PayoutsUnitOfWorkFactory,
    ProviderPayout,
)
from haatly.payouts.domain.model import (
    OrderEarning,
    PayoutStatus,
    confirm_intent,
    earning_of,
    fail_intent,
    hold_intent,
)
from haatly.platform.kernel import (
    SYSTEM,
    ActorRole,
    Clock,
    IdSource,
    Job,
    JobHandler,
    NewJob,
    PeriodicTask,
    TenantContext,
    enqueue_job,
)

PAYOUT_SWEEP_JOB = "payouts.sweep"
PAY_STORE_JOB = "payouts.pay_store"
BATCH = 500
PAID = "paid"
FAILED = "failed"


STATEMENT_ROWS = 50


def payout_task(every: timedelta) -> PeriodicTask:
    return PeriodicTask(name=PAYOUT_SWEEP_JOB, every=every, kind=PAYOUT_SWEEP_JOB)


class NotASellerError(PermissionError):
    pass


async def earnings_of(uow: PayoutsUnitOfWork, store_id: UUID) -> list[OrderEarning]:
    completed = await uow.orders.completed_for_store(store_id, BATCH)
    done = await uow.payouts.paid_orders([order.id for order in completed])
    earnings = []
    for order in completed:
        payment = await uow.payments.for_order(order.id)
        if order.id in done or payment is None or payment.status is not PaymentStatus.CAPTURED:
            continue
        refunds = [
            (refund.amount_paise, refund.fee_paise or 0)
            for refund in await uow.refunds.for_payment(payment.id)
            if refund.status is RefundStatus.PROCESSED
        ]
        gross = payment.captured_paise or 0
        earnings.append(earning_of(order.id, gross, payment.fee_paise or 0, refunds))
    return earnings


@dataclass
class Payouts:
    uow_factory: PayoutsUnitOfWorkFactory
    gateway: PayoutGateway
    applier: IntentApplying
    ids: IdSource
    clock: Clock
    backstop: timedelta = timedelta(seconds=30)

    async def statement(self, context: TenantContext) -> PayoutStatement:
        if context.role is not ActorRole.SELLER or context.store_id is None:
            raise NotASellerError
        async with self.uow_factory(context) as uow:
            earnings = await earnings_of(uow, context.store_id)
            held = await uow.payouts.held_for_store(context.store_id)
            recent = await uow.payouts.for_store(context.store_id, STATEMENT_ROWS)
        ready = sum(earning.amount_paise for earning in earnings)
        return PayoutStatement(ready, len(earnings), held, tuple(recent))

    async def sweep(self, _: Job) -> None:
        day = self.clock.now().date().isoformat()
        async with self.uow_factory(SYSTEM) as uow:
            for store_id in await uow.orders.stores_with_completed(BATCH):
                owner = await uow.payouts.store_owner(store_id)
                job = NewJob(
                    kind=PAY_STORE_JOB,
                    payload={"store_id": str(store_id), "user_id": str(owner)},
                    dedupe_key=f"{PAY_STORE_JOB}:{store_id}:{day}",
                )
                await enqueue_job(uow, self.ids, self.clock, job)

    async def pay_store(self, job: Job) -> None:
        store_id = UUID(str(job.payload["store_id"]))
        context = TenantContext(ActorRole.SELLER, UUID(str(job.payload["user_id"])), store_id)
        await self.pay(context, store_id)

    async def pay(self, context: TenantContext, store_id: UUID) -> Payout | None:
        payout, hold = await self.prepare(context, store_id)
        if payout is None or hold is None:
            return payout
        if await self.apply(hold, context) is IntentStatus.REJECTED:
            return await self.finish(context, payout, ProviderPayout("", FAILED))
        provider = await self.gateway.submit(payout.id, store_id, payout.amount_paise)
        return await self.finish(context, payout, provider)

    async def prepare(
        self, context: TenantContext, store_id: UUID
    ) -> tuple[Payout | None, UUID | None]:
        async with self.uow_factory(context) as uow:
            earnings = await earnings_of(uow, store_id)
            if not earnings:
                return None, None
            total = sum(earning.amount_paise for earning in earnings)
            status = PayoutStatus.CREATED if total > 0 else PayoutStatus.EMPTY
            payout = Payout(self.ids.new_id(), store_id, status, total)
            await uow.payouts.add(payout, earnings, self.clock.now())
            if total == 0:
                return payout, None
            legs = hold_intent(payout.id, store_id, total)
            intent = await record_intent(uow, self.ids, self.clock, legs, self.backstop)
        return payout, intent.id

    async def finish(
        self, context: TenantContext, payout: Payout, provider: ProviderPayout
    ) -> Payout:
        outcomes = {
            PAID: (PayoutStatus.PAID, confirm_intent),
            FAILED: (PayoutStatus.FAILED, fail_intent),
        }
        target, legs = outcomes.get(provider.status, (PayoutStatus.SUBMITTED, None))
        intent = None
        async with self.uow_factory(context) as uow:
            now = self.clock.now()
            await uow.payouts.move(payout.id, PayoutStatus.CREATED, target, provider.id, now)
            if legs is not None:
                new: NewIntent = legs(
                    self.ids.new_id(), payout.id, payout.store_id, payout.amount_paise
                )
                intent = await record_intent(uow, self.ids, self.clock, new, self.backstop)
        if intent is not None:
            await self.apply(intent.id, context)
        return Payout(payout.id, payout.store_id, target, payout.amount_paise, provider.id)

    async def apply(self, intent_id: UUID, context: TenantContext) -> IntentStatus:
        with contextlib.suppress(LedgerUnavailableError):
            return await self.applier.apply(intent_id, context)
        return IntentStatus.PENDING

    def handlers(self) -> dict[str, JobHandler]:
        return {PAYOUT_SWEEP_JOB: self.sweep, PAY_STORE_JOB: self.pay_store}
