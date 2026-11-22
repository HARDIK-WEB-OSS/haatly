from dataclasses import dataclass
from uuid import UUID

from haatly.inventory.kernel import IntentApplying
from haatly.ordering.app.jobs import apply_all
from haatly.ordering.app.orders import Ordering, placer_of
from haatly.ordering.app.ports import (
    NotAllowedToBuyError,
    Order,
    OrderingUnitOfWorkFactory,
    OrderNotFoundError,
)
from haatly.ordering.domain.model import InvalidTransitionError, OrderStatus
from haatly.platform.kernel import ActorRole, Cursor, Page, TenantContext, page_of

SELLER_MOVES = {
    OrderStatus.SHIPPED: OrderStatus.PAID,
    OrderStatus.DELIVERED: OrderStatus.SHIPPED,
}


def placed_key(order: Order) -> Cursor:
    return Cursor(order.placed_at, order.id)


def seller_store(context: TenantContext) -> UUID:
    if context.role is not ActorRole.SELLER or context.store_id is None:
        raise NotAllowedToBuyError
    return context.store_id


@dataclass
class OrderDesk:
    uow_factory: OrderingUnitOfWorkFactory
    ordering: Ordering
    applier: IntentApplying

    async def get(self, context: TenantContext, order_id: UUID) -> Order:
        async with self.uow_factory(context) as uow:
            order = await uow.orders.get(order_id)
        if order is None:
            raise OrderNotFoundError
        return order

    async def mine(self, context: TenantContext, limit: int, after: Cursor | None) -> Page[Order]:
        placer = placer_of(context)
        async with self.uow_factory(context) as uow:
            rows = await uow.orders.page_for_buyer(placer.user_id, limit, after)
        return page_of(rows, limit, placed_key)

    async def of_store(
        self, context: TenantContext, limit: int, after: Cursor | None
    ) -> Page[Order]:
        store_id = seller_store(context)
        async with self.uow_factory(context) as uow:
            rows = await uow.orders.page_for_store(store_id, limit, after)
        return page_of(rows, limit, placed_key)

    async def cancel(self, context: TenantContext, order_id: UUID) -> Order:
        placer = placer_of(context)
        async with self.uow_factory(context) as uow:
            order = await uow.orders.get(order_id)
            if order is None or order.placer != placer:
                raise OrderNotFoundError
            changed = await self.ordering.change(
                uow, order, OrderStatus.CANCELLED, "buyer_cancelled"
            )
            if not changed.changed:
                raise InvalidTransitionError("the order changed meanwhile")
        await apply_all(self.applier, changed.intents, placer)
        return await self.get(context, order_id)

    async def advance(self, context: TenantContext, order_id: UUID, target: OrderStatus) -> Order:
        store_id = seller_store(context)
        async with self.uow_factory(context) as uow:
            order = await uow.orders.get(order_id)
            if order is None or order.store_id != store_id:
                raise OrderNotFoundError
            if order.status is not SELLER_MOVES[target]:
                raise InvalidTransitionError(f"{order.status} cannot become {target}")
            changed = await self.ordering.change(uow, order, target)
            if not changed.changed:
                raise InvalidTransitionError("the order changed meanwhile")
        return await self.get(context, order_id)
