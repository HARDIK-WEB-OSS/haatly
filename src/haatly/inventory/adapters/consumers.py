from typing import cast

from haatly.inventory.adapters.unit_of_work import SqlStockRecords
from haatly.inventory.app.projection import project_settlement
from haatly.platform.public import Clock, EventConsumer, OutboxEvent, SqlUnitOfWork, UnitOfWork


def stock_levels_consumer(clock: Clock) -> EventConsumer:
    async def consume(uow: UnitOfWork, event: OutboxEvent) -> None:
        connection = cast(SqlUnitOfWork, uow).connection
        await project_settlement(SqlStockRecords(connection), event.payload, clock.now())

    return consume
