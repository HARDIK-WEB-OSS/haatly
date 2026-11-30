from collections.abc import Awaitable
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel
from sqlalchemy import text

from haatly.ordering.app.desk import OrderDesk
from haatly.ordering.app.ports import NotAllowedToBuyError, Order, OrderNotFoundError
from haatly.ordering.domain.model import InvalidTransitionError, OrderStatus
from haatly.platform.public import (
    ApiError,
    Page,
    PageAfter,
    PageSize,
    TenantContext,
    encode_cursor,
    read_for,
)
from haatly.stores.public import SellerContextDep, UserContextDep


class OrderLineOut(BaseModel):
    variant_id: UUID
    label: str
    quantity: int
    unit_price_paise: int


class OrderOut(BaseModel):
    id: UUID
    store_id: UUID
    status: str
    total_paise: int
    delivery_address: str
    delivery_pin: str
    placed_at: datetime
    expires_at: datetime
    cancel_reason: str | None
    lines: list[OrderLineOut]

    @classmethod
    def of(cls, order: Order) -> "OrderOut":
        return cls(
            id=order.id,
            store_id=order.store_id,
            status=order.status.value,
            total_paise=order.total_paise,
            delivery_address=order.delivery.address,
            delivery_pin=order.delivery.pin,
            placed_at=order.placed_at,
            expires_at=order.expires_at,
            cancel_reason=order.cancel_reason,
            lines=[
                OrderLineOut(
                    variant_id=line.variant_id,
                    label=line.label,
                    quantity=line.quantity,
                    unit_price_paise=line.unit_price_paise,
                )
                for line in order.lines
            ],
        )


class OrderPageOut(BaseModel):
    items: list[OrderOut]
    next: str | None

    @classmethod
    def of(cls, page: Page[Order]) -> "OrderPageOut":
        cursor = None if page.next is None else encode_cursor(page.next)
        return cls(items=[OrderOut.of(order) for order in page.items], next=cursor)


def desk_of(request: Request) -> OrderDesk:
    desk: OrderDesk = request.app.state.order_desk
    return desk


DeskDep = Annotated[OrderDesk, Depends(desk_of)]


def not_found() -> ApiError:
    return ApiError(status.HTTP_404_NOT_FOUND, "not_found", "no such order")


def conflict() -> ApiError:
    return ApiError(status.HTTP_409_CONFLICT, "invalid_transition", "the order cannot do that now")


async def guarded(call: Awaitable[Order]) -> OrderOut:
    try:
        order = await call
    except (OrderNotFoundError, NotAllowedToBuyError) as error:
        raise not_found() from error
    except InvalidTransitionError as error:
        raise conflict() from error
    return OrderOut.of(order)


router = APIRouter()


@router.get("/orders")
async def my_orders(
    context: UserContextDep, desk: DeskDep, after: PageAfter, limit: PageSize = 50
) -> OrderPageOut:
    try:
        return OrderPageOut.of(await desk.mine(context, limit, after))
    except NotAllowedToBuyError as error:
        raise ApiError(status.HTTP_403_FORBIDDEN, "forbidden", "admins have no orders") from error


@router.get("/orders/{order_id}")
async def one_order(order_id: UUID, context: UserContextDep, desk: DeskDep) -> OrderOut:
    return await guarded(desk.get(context, order_id))


@router.post("/orders/{order_id}/cancel")
async def cancel_order(order_id: UUID, context: UserContextDep, desk: DeskDep) -> OrderOut:
    return await guarded(desk.cancel(context, order_id))


@router.get("/seller/orders")
async def store_orders(
    context: SellerContextDep, desk: DeskDep, after: PageAfter, limit: PageSize = 50
) -> OrderPageOut:
    return OrderPageOut.of(await desk.of_store(context, limit, after))


async def advance(
    desk: OrderDesk, context: TenantContext, order_id: UUID, target: OrderStatus
) -> OrderOut:
    return await guarded(desk.advance(context, order_id, target))


@router.post("/seller/orders/{order_id}/ship")
async def ship_order(order_id: UUID, context: SellerContextDep, desk: DeskDep) -> OrderOut:
    return await advance(desk, context, order_id, OrderStatus.SHIPPED)


@router.post("/seller/orders/{order_id}/deliver")
async def deliver_order(order_id: UUID, context: SellerContextDep, desk: DeskDep) -> OrderOut:
    return await advance(desk, context, order_id, OrderStatus.DELIVERED)


ORDER_EVENTS = text("""
SELECT to_status, reason, occurred_at
FROM ordering.order_events
WHERE order_id = :id
ORDER BY occurred_at, id
""")


class OrderEventOut(BaseModel):
    status: str
    reason: str | None
    at: datetime


@router.get("/orders/{order_id}/events")
async def order_events(
    order_id: UUID, request: Request, context: UserContextDep, desk: DeskDep
) -> list[OrderEventOut]:
    await guarded(desk.get(context, order_id))
    rows = await read_for(request, context, ORDER_EVENTS, {"id": order_id})
    return [
        OrderEventOut(status=row.to_status, reason=row.reason, at=row.occurred_at) for row in rows
    ]
