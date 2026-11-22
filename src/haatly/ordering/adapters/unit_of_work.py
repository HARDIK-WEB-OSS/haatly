from sqlalchemy.ext.asyncio import AsyncEngine

from haatly.inventory.public import SqlInventoryUnitOfWork
from haatly.ordering.adapters.sql_orders import SqlOrderRepository
from haatly.platform.public import TenantContext


class SqlOrderingUnitOfWork(SqlInventoryUnitOfWork):
    @property
    def orders(self) -> SqlOrderRepository:
        return SqlOrderRepository(self.connection)


class SqlOrderingUnitOfWorkFactory:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    def __call__(self, context: TenantContext) -> SqlOrderingUnitOfWork:
        return SqlOrderingUnitOfWork(self.engine, context)
