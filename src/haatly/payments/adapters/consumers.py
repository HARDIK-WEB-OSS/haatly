from typing import cast

from haatly.payments.adapters.unit_of_work import SqlPaymentRecords
from haatly.payments.app.refunds import on_order_changed
from haatly.platform.public import (
    Clock,
    EventConsumer,
    IdSource,
    OutboxEvent,
    SqlUnitOfWork,
    UnitOfWork,
)

REFUND_CONSUMER = "payments.refund_on_order_change"


def refund_consumer(ids: IdSource, clock: Clock) -> EventConsumer:
    async def consume(uow: UnitOfWork, event: OutboxEvent) -> None:
        records = SqlPaymentRecords(cast(SqlUnitOfWork, uow).connection)
        await on_order_changed(records, uow, ids, clock, event.payload)

    return consume
