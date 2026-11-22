from typing import cast

from haatly.ordering.adapters.sql_orders import SqlOrderRepository
from haatly.ordering.app.jobs import on_intent_settled
from haatly.platform.public import (
    Clock,
    EventConsumer,
    IdSource,
    OutboxEvent,
    SqlUnitOfWork,
    UnitOfWork,
)

ORDER_SETTLEMENT_CONSUMER = "ordering.intent_settled"


class SqlOrderRecords:
    def __init__(self, uow: SqlUnitOfWork) -> None:
        self.orders = SqlOrderRepository(uow.connection)


def order_settlement_consumer(ids: IdSource, clock: Clock) -> EventConsumer:
    async def consume(uow: UnitOfWork, event: OutboxEvent) -> None:
        records = SqlOrderRecords(cast(SqlUnitOfWork, uow))
        await on_intent_settled(records, uow, ids, clock, event.payload)

    return consume
