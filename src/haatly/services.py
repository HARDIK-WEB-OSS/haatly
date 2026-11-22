from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncEngine

from haatly.identity.public import prune_sessions
from haatly.inventory.public import (
    STOCK_LEVELS_CONSUMER,
    Holds,
    SqlInventoryUnitOfWorkFactory,
    Stock,
    stock_levels_consumer,
)
from haatly.ledger.public import (
    INTENT_SETTLED,
    IntentApplier,
    LedgerGateway,
    LedgerSettings,
    SqlLedgerUnitOfWorkFactory,
)
from haatly.ordering.public import (
    ORDER_CHANGED,
    ORDER_SETTLEMENT_CONSUMER,
    OrderDesk,
    Ordering,
    OrderJobs,
    SqlOrderingUnitOfWorkFactory,
    complete_task,
    expire_task,
    order_settlement_consumer,
)
from haatly.payments.public import (
    REFUND_CONSUMER,
    Captures,
    Checkout,
    FakeRazorpay,
    PaymentDesk,
    PaymentProvider,
    PaymentSettings,
    Poller,
    ProviderKind,
    RazorpayHttp,
    Refunds,
    Returns,
    SellerRefunds,
    Settlements,
    SqlPaymentsUnitOfWorkFactory,
    WebhookInbox,
    WebhookWorker,
    payment_job_handlers,
    poll_task,
    razorpay_client,
    refund_consumer,
)
from haatly.payouts.public import (
    Payouts,
    SimulatedPayouts,
    SqlPayoutsUnitOfWorkFactory,
    payout_task,
)
from haatly.platform.public import (
    SYSTEM,
    Clock,
    EventConsumer,
    IdSource,
    Job,
    JobHandler,
    PeriodicTask,
    SqlUnitOfWorkFactory,
    Subscriptions,
    SystemClock,
    Uuid7Source,
    prune_platform,
)
from haatly.reconciliation.public import (
    RECONCILE_JOB,
    Reconciliation,
    SqlReconciliationUnitOfWorkFactory,
    reconcile_task,
)


@dataclass
class Commerce:
    stock: Stock
    ordering: Ordering
    order_desk: OrderDesk
    order_jobs: OrderJobs
    checkout: Checkout
    payment_desk: PaymentDesk
    captures: Captures
    refunds: Refunds
    poller: Poller
    webhook_inbox: WebhookInbox
    webhook_worker: WebhookWorker
    seller_refunds: SellerRefunds
    returns: Returns
    settlements: Settlements
    payouts: Payouts
    reconciliation: Reconciliation
    prune: JobHandler

    def handlers(self) -> dict[str, JobHandler]:
        ordering = dict(self.order_jobs.handlers())
        payments = payment_job_handlers(
            self.checkout, self.poller, self.refunds, self.webhook_worker
        )
        extra = {RECONCILE_JOB: self.reconciliation.run, PRUNE_JOB: self.prune}
        settlements = dict(self.settlements.handlers())
        return ordering | payments | settlements | self.payouts.handlers() | extra


@asynccontextmanager
async def payment_provider(settings: PaymentSettings) -> AsyncIterator[PaymentProvider]:
    if settings.payments_provider is ProviderKind.FAKE:
        yield FakeRazorpay()
        return
    key_id = settings.razorpay_key_id.get_secret_value()
    client = razorpay_client(
        settings.razorpay_base_url,
        key_id,
        settings.razorpay_key_secret.get_secret_value(),
        settings.razorpay_timeout_seconds,
    )
    async with client:
        yield RazorpayHttp(client, key_id)


def build_commerce(
    engine: AsyncEngine,
    gateway: LedgerGateway,
    provider: PaymentProvider,
    ledger: LedgerSettings,
    payments: PaymentSettings,
) -> Commerce:
    clock = SystemClock()
    ids = Uuid7Source(clock)
    backstop = timedelta(seconds=ledger.ledger_backstop_seconds)
    applier = IntentApplier(SqlLedgerUnitOfWorkFactory(engine), gateway, ids, clock)
    orders_uow = SqlOrderingUnitOfWorkFactory(engine)
    payments_uow = SqlPaymentsUnitOfWorkFactory(engine)
    holds = Holds(ids, clock, backstop)
    ordering = Ordering(ids, clock, holds, payments.order_hold_seconds)
    captures = Captures(payments_uow, ordering, applier, clock, ids, backstop)
    refunds = Refunds(payments_uow, ordering, provider, ids, clock, applier, backstop)
    secret = payments.razorpay_webhook_secret.get_secret_value()
    return Commerce(
        stock=Stock(SqlInventoryUnitOfWorkFactory(engine), applier, ids, clock, backstop),
        ordering=ordering,
        order_desk=OrderDesk(orders_uow, ordering, applier),
        order_jobs=OrderJobs(orders_uow, ordering, applier),
        checkout=Checkout(payments_uow, ordering, applier, provider, ids, clock),
        payment_desk=PaymentDesk(payments_uow, provider.key_id),
        captures=captures,
        refunds=refunds,
        poller=Poller(payments_uow, provider, captures, clock),
        webhook_inbox=WebhookInbox(payments_uow, ids, clock, secret),
        webhook_worker=WebhookWorker(payments_uow, captures, refunds, clock),
        seller_refunds=SellerRefunds(payments_uow, ordering, ids, clock),
        returns=Returns(payments_uow, ordering, holds, applier, ids, clock),
        settlements=Settlements(payments_uow, applier, ids, clock, backstop),
        payouts=Payouts(
            SqlPayoutsUnitOfWorkFactory(engine), SimulatedPayouts(), applier, ids, clock, backstop
        ),
        reconciliation=Reconciliation(
            SqlReconciliationUnitOfWorkFactory(engine), provider, gateway, refunds, clock
        ),
        prune=prune_handler(engine, clock),
    )


PRUNE_JOB = "platform.prune"


def prune_handler(engine: AsyncEngine, clock: Clock) -> JobHandler:
    async def prune(_: Job) -> None:
        async with SqlUnitOfWorkFactory(engine)(SYSTEM) as uow:
            now = clock.now()
            await prune_platform(uow.connection, now)
            await prune_sessions(uow.connection, now)

    return prune


def commerce_consumers(ids: IdSource, clock: Clock) -> dict[str, EventConsumer]:
    return {
        STOCK_LEVELS_CONSUMER: stock_levels_consumer(clock),
        ORDER_SETTLEMENT_CONSUMER: order_settlement_consumer(ids, clock),
        REFUND_CONSUMER: refund_consumer(ids, clock),
    }


def commerce_subscriptions() -> Subscriptions:
    return Subscriptions(
        {
            INTENT_SETTLED: (STOCK_LEVELS_CONSUMER, ORDER_SETTLEMENT_CONSUMER),
            ORDER_CHANGED: (REFUND_CONSUMER,),
        }
    )


def commerce_tasks(payments: PaymentSettings) -> tuple[PeriodicTask, ...]:
    return (
        expire_task(timedelta(seconds=payments.orders_expire_every_seconds)),
        complete_task(timedelta(hours=1)),
        poll_task(timedelta(seconds=payments.payments_poll_every_seconds)),
        payout_task(timedelta(days=7)),
        reconcile_task(timedelta(days=1)),
        PeriodicTask(name=PRUNE_JOB, every=timedelta(days=1), kind=PRUNE_JOB),
    )
