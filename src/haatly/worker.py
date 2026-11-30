import asyncio
import contextlib
import signal
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncEngine

from haatly.catalog.public import product_images, sweep_task
from haatly.inventory.public import OnHandProjection, SqlInventoryUnitOfWorkFactory
from haatly.ledger.public import (
    IntentApplier,
    LedgerGateway,
    LedgerSettings,
    Reconciler,
    SqlLedgerUnitOfWorkFactory,
    ledger_job_handlers,
    open_tigerbeetle,
    reconcile_task,
)
from haatly.payments.public import PaymentSettings
from haatly.platform.public import (
    DELIVER_EVENT_JOB,
    DbRole,
    EventDelivery,
    JobHandler,
    JobRunner,
    ObjectStore,
    ObjectStoreSettings,
    OutboxRelay,
    PeriodicTask,
    PgLeaderLock,
    PgWakeup,
    Scheduler,
    Settings,
    SqlUnitOfWorkFactory,
    SystemClock,
    Uuid7Source,
    Worker,
    configure_logging,
    create_engine,
    database_url,
    open_object_store,
    plain_dsn,
    unit_random,
)
from haatly.services import (
    PRUNE_JOB,
    PRUNE_TASK,
    build_commerce,
    commerce_consumers,
    commerce_subscriptions,
    commerce_tasks,
    payment_provider,
    prune_handler,
)


@asynccontextmanager
async def commerce_parts(
    engine: AsyncEngine,
    gateway: LedgerGateway,
    ledger: LedgerSettings,
    payments: PaymentSettings | None,
) -> AsyncIterator[tuple[dict[str, JobHandler], tuple[PeriodicTask, ...]]]:
    if payments is None:
        yield {}, ()
        return
    async with payment_provider(payments) as provider:
        commerce = build_commerce(engine, gateway, provider, ledger, payments)
        yield commerce.handlers(), commerce_tasks(payments)


@asynccontextmanager
async def built_worker(
    settings: Settings,
    ledger: LedgerSettings,
    payments: PaymentSettings | None,
    objects: ObjectStore | None = None,
) -> AsyncIterator[Worker]:
    url = database_url(settings, DbRole.APP)
    engine = create_engine(url, pool_size=4)
    clock = SystemClock()
    ids = Uuid7Source(clock)
    uow_factory = SqlUnitOfWorkFactory(engine)
    ledger_uow_factory = SqlLedgerUnitOfWorkFactory(engine)
    delivery = EventDelivery(uow_factory, clock, consumers=commerce_consumers(ids, clock))
    wakeup = PgWakeup(plain_dsn(url))
    wanted = payments if settings.feature_checkout else None
    async with (
        open_tigerbeetle(ledger) as gateway,
        open_object_store(ObjectStoreSettings(), objects) as store,
        commerce_parts(engine, gateway, ledger, wanted) as (commerce_handlers, commerce_jobs),
    ):
        images = product_images(engine, store, ids, clock)
        applier = IntentApplier(ledger_uow_factory, gateway, ids, clock)
        reconciler = Reconciler(
            ledger_uow_factory,
            gateway,
            applier,
            clock,
            projections=(OnHandProjection(SqlInventoryUnitOfWorkFactory(engine)),),
            grace=timedelta(seconds=ledger.ledger_backstop_seconds),
        )
        core: dict[str, JobHandler] = {
            DELIVER_EVENT_JOB: delivery,
            PRUNE_JOB: prune_handler(engine, clock),
        }
        handlers = (
            core | images.handlers() | ledger_job_handlers(applier, reconciler) | commerce_handlers
        )
        every = timedelta(seconds=ledger.ledger_reconcile_every_seconds)
        tasks = (
            reconcile_task(every),
            PRUNE_TASK,
            sweep_task(timedelta(minutes=30)),
            *commerce_jobs,
        )
        worker = Worker(
            relay=OutboxRelay(uow_factory, ids, clock, commerce_subscriptions()),
            runner=JobRunner(uow_factory, clock, handlers, unit_random),
            scheduler=Scheduler(PgLeaderLock(plain_dsn(url)), uow_factory, ids, clock, tasks),
            wakeup=wakeup,
            idle_seconds=settings.worker_idle_seconds,
        )
        try:
            yield worker
        finally:
            await worker.scheduler.resign()
            await wakeup.close()
            await engine.dispose()


def install_stop_handlers(stop: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()
    for signal_number in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(signal_number, stop.set)


async def run(settings: Settings, ledger: LedgerSettings, payments: PaymentSettings | None) -> None:
    stop = asyncio.Event()
    install_stop_handlers(stop)
    async with built_worker(settings, ledger, payments) as worker:
        await worker.run(stop)


def main() -> None:
    configure_logging()
    settings = Settings()
    payments = PaymentSettings() if settings.feature_checkout else None
    asyncio.run(run(settings, LedgerSettings(), payments))


if __name__ == "__main__":
    main()
