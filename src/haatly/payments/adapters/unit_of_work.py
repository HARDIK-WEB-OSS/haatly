from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from haatly.ordering.public import SqlOrderingUnitOfWork
from haatly.payments.adapters.sql_payments import (
    SqlInboxRepository,
    SqlPaymentRepository,
    SqlRefundRepository,
)
from haatly.platform.public import TenantContext


class SqlPaymentRecords:
    def __init__(self, connection: AsyncConnection) -> None:
        self.payments = SqlPaymentRepository(connection)
        self.refunds = SqlRefundRepository(connection)
        self.inbox = SqlInboxRepository(connection)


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


class SqlPaymentsUnitOfWorkFactory:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    def __call__(self, context: TenantContext) -> SqlPaymentsUnitOfWork:
        return SqlPaymentsUnitOfWork(self.engine, context)
