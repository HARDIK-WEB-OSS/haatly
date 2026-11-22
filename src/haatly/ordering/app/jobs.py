from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from haatly.inventory.kernel import IntentApplying
from haatly.ledger.kernel import Intent, LedgerUnavailableError
from haatly.ordering.app.orders import Ordering
from haatly.ordering.app.ports import (
    Order,
    OrderingUnitOfWorkFactory,
    OrderNotFoundError,
    OrderRecords,
    Placer,
)
from haatly.ordering.domain.model import RETURN_WINDOW, OrderStatus
from haatly.platform.kernel import (
    SYSTEM,
    ActorRole,
    Clock,
    IdSource,
    Job,
    JobHandler,
    JsonObject,
    NewJob,
    PeriodicTask,
    UnitOfWork,
    enqueue_job,
)

EXPIRE_SWEEP_JOB = "ordering.expire_sweep"
EXPIRE_ORDER_JOB = "ordering.expire_order"
AFTER_INTENT_JOB = "ordering.after_intent"
COMPLETE_SWEEP_JOB = "ordering.complete_sweep"
COMPLETE_ORDER_JOB = "ordering.complete_order"
HOLD_KIND = "inventory.hold"
CAPTURE_KIND = "inventory.capture"
REJECTED = "rejected"
SWEEP_BATCH = 200


def found_delivered_at(order: Order) -> datetime:
    if order.delivered_at is None:
        raise OrderNotFoundError
    return order.delivered_at


def placer_payload(placer: Placer) -> dict[str, str | None]:
    return {
        "role": placer.role.value,
        "user_id": str(placer.user_id),
        "store_id": None if placer.store_id is None else str(placer.store_id),
    }


def placer_from(payload: JsonObject) -> Placer:
    store = payload.get("store_id")
    return Placer(
        ActorRole(str(payload["role"])),
        UUID(str(payload["user_id"])),
        None if store is None else UUID(str(store)),
    )


def order_job(job_kind: str, order_id: UUID, placer: Placer, **extra: str) -> NewJob:
    payload: dict[str, str | None] = {"order_id": str(order_id), **placer_payload(placer), **extra}
    suffix = ":".join([str(order_id), *extra.values()])
    return NewJob(kind=job_kind, payload=payload, dedupe_key=f"{job_kind}:{suffix}")


def complete_task(every: timedelta) -> PeriodicTask:
    return PeriodicTask(name=COMPLETE_SWEEP_JOB, every=every, kind=COMPLETE_SWEEP_JOB)


def expire_task(every: timedelta) -> PeriodicTask:
    return PeriodicTask(name=EXPIRE_SWEEP_JOB, every=every, kind=EXPIRE_SWEEP_JOB)


async def apply_all(applier: IntentApplying, intents: Iterable[Intent], placer: Placer) -> None:
    for intent in intents:
        try:
            await applier.apply(intent.id, placer.context)
        except LedgerUnavailableError:
            return


async def on_intent_settled(
    records: OrderRecords, uow: UnitOfWork, ids: IdSource, clock: Clock, payload: JsonObject
) -> None:
    kind = str(payload["kind"])
    if kind not in (HOLD_KIND, CAPTURE_KIND) or payload["status"] != REJECTED:
        return
    order = await records.orders.find_by_movement(UUID(str(payload["reference_id"])))
    if order is None:
        return
    job = order_job(AFTER_INTENT_JOB, order.id, order.placer, kind=kind)
    await enqueue_job(uow, ids, clock, job)


@dataclass
class OrderJobs:
    uow_factory: OrderingUnitOfWorkFactory
    ordering: Ordering
    applier: IntentApplying

    async def sweep(self, job: Job) -> None:
        clock = self.ordering.clock
        async with self.uow_factory(SYSTEM) as uow:
            for overdue in await uow.orders.overdue(clock.now(), SWEEP_BATCH):
                expiry = order_job(EXPIRE_ORDER_JOB, overdue.order_id, overdue.placer)
                await enqueue_job(uow, self.ordering.ids, clock, expiry)

    async def expire(self, job: Job) -> None:
        placer = placer_from(job.payload)
        async with self.uow_factory(placer.context) as uow:
            order = await uow.orders.get(UUID(str(job.payload["order_id"])))
            if order is None or order.status is not OrderStatus.PENDING_PAYMENT:
                return
            if order.expires_at > self.ordering.clock.now():
                return
            changed = await self.ordering.change(uow, order, OrderStatus.EXPIRED, "hold_expired")
        await apply_all(self.applier, changed.intents, placer)

    async def sweep_delivered(self, job: Job) -> None:
        clock = self.ordering.clock
        async with self.uow_factory(SYSTEM) as uow:
            cutoff = clock.now() - RETURN_WINDOW
            for due in await uow.orders.delivered_before(cutoff, SWEEP_BATCH):
                completion = order_job(COMPLETE_ORDER_JOB, due.order_id, due.placer)
                await enqueue_job(uow, self.ordering.ids, clock, completion)

    async def complete(self, job: Job) -> None:
        placer = placer_from(job.payload)
        async with self.uow_factory(placer.context) as uow:
            order = await uow.orders.get(UUID(str(job.payload["order_id"])))
            if order is None or order.status is not OrderStatus.DELIVERED:
                return
            if found_delivered_at(order) + RETURN_WINDOW > self.ordering.clock.now():
                return
            await self.ordering.change(uow, order, OrderStatus.COMPLETED, "return_window_closed")

    async def after_intent(self, job: Job) -> None:
        placer = placer_from(job.payload)
        async with self.uow_factory(placer.context) as uow:
            order = await uow.orders.get(UUID(str(job.payload["order_id"])))
            if order is None:
                return
            if job.payload["kind"] == HOLD_KIND and order.status is OrderStatus.PENDING_PAYMENT:
                await self.ordering.change(uow, order, OrderStatus.CANCELLED, "out_of_stock")
            elif job.payload["kind"] == CAPTURE_KIND and order.status is OrderStatus.PAID:
                await self.ordering.change(uow, order, OrderStatus.REFUND_PENDING, "capture_lapsed")

    def handlers(self) -> Mapping[str, JobHandler]:
        return {
            EXPIRE_SWEEP_JOB: self.sweep,
            EXPIRE_ORDER_JOB: self.expire,
            AFTER_INTENT_JOB: self.after_intent,
            COMPLETE_SWEEP_JOB: self.sweep_delivered,
            COMPLETE_ORDER_JOB: self.complete,
        }
