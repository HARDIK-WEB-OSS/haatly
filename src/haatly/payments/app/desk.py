from dataclasses import dataclass
from uuid import UUID

from haatly.payments.app.ports import Payment, PaymentsUnitOfWorkFactory
from haatly.platform.kernel import TenantContext


@dataclass
class PaymentDesk:
    uow_factory: PaymentsUnitOfWorkFactory
    key_id: str

    async def for_order(self, context: TenantContext, order_id: UUID) -> Payment | None:
        async with self.uow_factory(context) as uow:
            if await uow.orders.get(order_id) is None:
                return None
            return await uow.payments.for_order(order_id)
