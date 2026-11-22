from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from haatly.ordering.public import SqlOrderingUnitOfWork
from haatly.payments.adapters.sql_payments import (
    SqlInboxRepository,
    SqlPaymentRepository,
    SqlRefundRepository,
    SqlReturnRepository,
    SqlSettlementRepository,
)
from haatly.platform.public import TenantContext


class SqlPaymentRecords:
    def __init__(self, connection: AsyncConnection) -> None:
        self.payments = SqlPaymentRepository(connection)
        self.refunds = SqlRefundRepository(connection)
        self.inbox = SqlInboxRepository(connection)
        self.returns = SqlReturnRepository(connection)
        self.settlements = SqlSettlementRepository(connection)


class SqlPaymentsUnitOfWork(SqlOrderingUnitOfWork):
    @property
    def payments(self) -> SqlPaymentRepository:
        return SqlPaymentRepository(self.connection)

    @property
    def refunds(self) -> SqlRefundRepository:
        return SqlRefundRepository(self.connection)

    @property
    def inbox(self) -> SqlInboxRepository:
        return SqlInboxRepository(self.connection)

    @property
    def returns(self) -> SqlReturnRepository:
        return SqlReturnRepository(self.connection)

    @property
    def settlements(self) -> SqlSettlementRepository:
        return SqlSettlementRepository(self.connection)


class SqlPaymentsUnitOfWorkFactory:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    def __call__(self, context: TenantContext) -> SqlPaymentsUnitOfWork:
        return SqlPaymentsUnitOfWork(self.engine, context)
