from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from haatly.inventory.adapters.sql_inventory import SqlMovementRepository, SqlStockLevelRepository
from haatly.ledger.public import SqlLedgerUnitOfWork
from haatly.platform.public import TenantContext


class SqlStockRecords:
    def __init__(self, connection: AsyncConnection) -> None:
        self.movements = SqlMovementRepository(connection)
        self.levels = SqlStockLevelRepository(connection)


class SqlInventoryUnitOfWork(SqlLedgerUnitOfWork):
    @property
    def movements(self) -> SqlMovementRepository:
        return SqlMovementRepository(self.connection)

    @property
    def levels(self) -> SqlStockLevelRepository:
        return SqlStockLevelRepository(self.connection)


class SqlInventoryUnitOfWorkFactory:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    def __call__(self, context: TenantContext) -> SqlInventoryUnitOfWork:
        return SqlInventoryUnitOfWork(self.engine, context)
