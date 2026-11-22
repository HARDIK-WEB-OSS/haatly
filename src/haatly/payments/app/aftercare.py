import contextlib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from haatly.inventory.kernel import Holds, IntentApplying, Line
from haatly.ledger.kernel import LedgerUnavailableError, record_intent
from haatly.ordering.kernel import (
    RETURN_WINDOW,
    NotAllowedToBuyError,
    Order,
    Ordering,
    OrderNotFoundError,
    OrderStatus,
    placer_of,
    placer_payload,
)
from haatly.payments.app.ports import (
    PaymentsUnitOfWork,
    PaymentsUnitOfWorkFactory,
    ReturnRequest,
    ReturnStatus,
    found,
)
from haatly.payments.app.refunds import START_REFUND_JOB, committed
from haatly.payments.domain.money import settlement_intent
from haatly.platform.kernel import (
    SYSTEM,
    ActorRole,
    Clock,
    IdSource,
    Job,
    JobHandler,
    NewJob,
    TenantContext,
    enqueue_job,
)

RECORD_SETTLEMENT_JOB = "payments.record_settlement"
REFUNDABLE = frozenset({OrderStatus.PAID, OrderStatus.SHIPPED, OrderStatus.DELIVERED})


class InvalidRefundError(ValueError):
    pass


class InvalidReturnError(ValueError):
    pass


def store_of(context: TenantContext) -> UUID:
    if context.role is not ActorRole.SELLER or context.store_id is None:
        raise NotAllowedToBuyError
    return context.store_id


async def store_order(uow: PaymentsUnitOfWork, store_id: UUID, order_id: UUID) -> Order:
    order = await uow.orders.get(order_id)
    if order is None or order.store_id != store_id:
        raise OrderNotFoundError
    return order


@dataclass
class SellerRefunds:
    uow_factory: PaymentsUnitOfWorkFactory
    ordering: Ordering
    ids: IdSource
    clock: Clock

    async def request(
        self, context: TenantContext, order_id: UUID, amount: int, reason: str, key: str
    ) -> int:
        store_id = store_of(context)
        async with self.uow_factory(context) as uow:
            order = await store_order(uow, store_id, order_id)
            payment = found(await uow.payments.for_order(order_id))
            if order.status not in REFUNDABLE or payment.captured_paise is None:
                raise InvalidRefundError("this order cannot be refunded now")
            remaining = payment.captured_paise - committed(
                await uow.refunds.for_payment(payment.id)
            )
            if not 0 < amount <= remaining:
                raise InvalidRefundError("the amount is more than what is left to refund")
            if amount == remaining:
                await self.whole(uow, order)
                return amount
            job = NewJob(
                kind=START_REFUND_JOB,
                payload={
                    "order_id": str(order_id),
                    "reason": reason,
                    "request_key": f"seller:{key}",
                    "amount_paise": str(amount),
                    **placer_payload(payment.placer),
                },
                dedupe_key=f"{START_REFUND_JOB}:{order_id}:seller:{key}",
            )
            await enqueue_job(uow, self.ids, self.clock, job)
        return amount

    async def whole(self, uow: PaymentsUnitOfWork, order: Order) -> None:
        if order.status is not OrderStatus.PAID:
            raise InvalidRefundError("after shipping, a full refund goes through a return")
        await self.ordering.change(uow, order, OrderStatus.REFUND_PENDING, "seller_refund")


@dataclass
class Returns:
    uow_factory: PaymentsUnitOfWorkFactory
    ordering: Ordering
    holds: Holds
    applier: IntentApplying
    ids: IdSource
    clock: Clock

    async def request(self, context: TenantContext, order_id: UUID, reason: str) -> ReturnRequest:
        placer = placer_of(context)
        async with self.uow_factory(context) as uow:
            order = await uow.orders.get(order_id)
            if order is None or order.placer != placer:
                raise OrderNotFoundError
            delivered_at = order.delivered_at
            open_window = (
                delivered_at is not None and delivered_at + RETURN_WINDOW > self.clock.now()
            )
            if order.status is not OrderStatus.DELIVERED or not open_window:
                raise InvalidReturnError("only a delivered order can be returned within 7 days")
            request = ReturnRequest(
                self.ids.new_id(), order.id, order.store_id, placer, ReturnStatus.REQUESTED, reason
            )
            await uow.returns.add(request, self.clock.now())
            await self.ordering.change(uow, order, OrderStatus.RETURN_REQUESTED, "return")
        return request

    async def decide(self, context: TenantContext, return_id: UUID, action: str) -> ReturnRequest:
        store_id = store_of(context)
        restocked = None
        async with self.uow_factory(context) as uow:
            request = await uow.returns.get(return_id)
            if request is None or request.store_id != store_id:
                raise OrderNotFoundError
            order = await store_order(uow, store_id, request.order_id)
            restocked = await self.act(uow, request, order, action)
            current = found(await uow.returns.get(return_id))
        if restocked is not None:
            with contextlib.suppress(LedgerUnavailableError):
                await self.applier.apply(restocked, context)
        return current

    async def act(
        self, uow: PaymentsUnitOfWork, request: ReturnRequest, order: Order, action: str
    ) -> UUID | None:
        now = self.clock.now()
        current, target = TRANSITIONS[action]
        if request.status not in current or not await uow.returns.move(
            request.id, request.status, target, now
        ):
            raise InvalidReturnError(f"a {request.status} return cannot be {action}d")
        if target is ReturnStatus.REJECTED:
            await self.ordering.change(uow, order, OrderStatus.COMPLETED, "return_rejected")
        if target is not ReturnStatus.RECEIVED:
            return None
        lines = tuple(Line(line.variant_id, line.quantity) for line in order.lines)
        _, intent = await self.holds.restock(uow, order.store_id, lines)
        await self.ordering.change(uow, order, OrderStatus.REFUND_PENDING, "return_received")
        return intent.id


TRANSITIONS: Mapping[str, tuple[frozenset[ReturnStatus], ReturnStatus]] = {
    "approve": (frozenset({ReturnStatus.REQUESTED}), ReturnStatus.APPROVED),
    "reject": (frozenset({ReturnStatus.REQUESTED, ReturnStatus.APPROVED}), ReturnStatus.REJECTED),
    "receive": (frozenset({ReturnStatus.APPROVED}), ReturnStatus.RECEIVED),
}


@dataclass
class Settlements:
    uow_factory: PaymentsUnitOfWorkFactory
    applier: IntentApplying
    ids: IdSource
    clock: Clock
    backstop: timedelta = timedelta(seconds=30)

    async def record(self, provider_settlement_id: str, net: int, fee: int) -> UUID:
        legs_of = settlement_intent
        async with self.uow_factory(SYSTEM) as uow:
            settlement_id = await uow.settlements.add(
                self.ids.new_id(), provider_settlement_id, net, fee, self.clock.now()
            )
            intent = await record_intent(
                uow, self.ids, self.clock, legs_of(settlement_id, net, fee), self.backstop
            )
        with contextlib.suppress(LedgerUnavailableError):
            await self.applier.apply(intent.id, SYSTEM)
        return settlement_id

    async def from_job(self, job: Job) -> None:
        payload = job.payload
        await self.record(
            str(payload["provider_settlement_id"]),
            int(str(payload["net_paise"])),
            int(str(payload["fee_paise"])),
        )

    def handlers(self) -> Mapping[str, JobHandler]:
        return {RECORD_SETTLEMENT_JOB: self.from_job}
