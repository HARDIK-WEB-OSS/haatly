import asyncio
import contextlib
import signal
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta

from haatly.inventory.public import OnHandProjection, SqlInventoryUnitOfWorkFactory
from haatly.ledger.public import (
    IntentApplier,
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
    JobRunner,
    OutboxRelay,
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
    plain_dsn,
    unit_random,
)
from haatly.services import (
    build_commerce,
    commerce_consumers,
    commerce_subscriptions,
    commerce_tasks,
    payment_provider,
)


@asynccontextmanager
async def built_worker(
    settings: Settings, ledger: LedgerSettings, payments: PaymentSettings
) -> AsyncIterator[Worker]:
    url = database_url(settings, DbRole.APP)
    engine = create_engine(url, pool_size=4)
    clock = SystemClock()
    ids = Uuid7Source(clock)
    uow_factory = SqlUnitOfWorkFactory(engine)
    ledger_uow_factory = SqlLedgerUnitOfWorkFactory(engine)
    delivery = EventDelivery(uow_factory, clock, consumers=commerce_consumers(ids, clock))
    wakeup = PgWakeup(plain_dsn(url))
    async with open_tigerbeetle(ledger) as gateway, payment_provider(payments) as provider:
        commerce = build_commerce(engine, gateway, provider, ledger, payments)
        applier = IntentApplier(ledger_uow_factory, gateway, ids, clock)
        reconciler = Reconciler(
            ledger_uow_factory,
            gateway,
            applier,
            clock,
            projections=(OnHandProjection(SqlInventoryUnitOfWorkFactory(engine)),),
            grace=timedelta(seconds=ledger.ledger_backstop_seconds),
        )
        handlers = (
            {DELIVER_EVENT_JOB: delivery}
            | ledger_job_handlers(applier, reconciler)
            | commerce.handlers()
        )
        every = timedelta(seconds=ledger.ledger_reconcile_every_seconds)
        tasks = (reconcile_task(every), *commerce_tasks(payments))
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


async def run(settings: Settings, ledger: LedgerSettings, payments: PaymentSettings) -> None:
    stop = asyncio.Event()
    install_stop_handlers(stop)
    async with built_worker(settings, ledger, payments) as worker:
        await worker.run(stop)


def main() -> None:
    configure_logging()
    asyncio.run(run(Settings(), LedgerSettings(), PaymentSettings()))


if __name__ == "__main__":
    main()
