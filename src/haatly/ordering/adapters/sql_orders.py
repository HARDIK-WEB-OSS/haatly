from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    and_,
    func,
    insert,
    literal,
    or_,
    select,
    text,
    tuple_,
    update,
)
from sqlalchemy.ext.asyncio import AsyncConnection

from haatly.ordering.adapters.tables import order_events, order_lines, orders, storefront_variants
from haatly.ordering.app.ports import (
    LiveUsage,
    Order,
    Overdue,
    Placer,
    Transition,
    VariantOffer,
)
from haatly.ordering.domain.model import Delivery, OrderStatus, PricedLine
from haatly.platform.public import ActorRole, Cursor

BUYER_LOCK = text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))")
LIVE = OrderStatus.PENDING_PAYMENT.value


def placer_from_row(row: Any) -> Placer:
    return Placer(ActorRole(row.placed_by_role), row.buyer_user_id, row.placed_by_store_id)


def order_from_row(row: Any, lines: tuple[PricedLine, ...]) -> Order:
    return Order(
        id=row.id,
        store_id=row.store_id,
        placer=placer_from_row(row),
        status=OrderStatus(row.status),
        total_paise=row.total_paise,
        platform_fee_bps=row.platform_fee_bps,
        delivery=Delivery(row.delivery_address, row.delivery_pin),
        hold_id=row.hold_id,
        expires_at=row.expires_at,
        placed_at=row.placed_at,
        updated_at=row.updated_at,
        lines=lines,
        capture_id=row.capture_id,
        cancel_reason=row.cancel_reason,
        delivered_at=row.delivered_at,
    )


def before(cursor: Cursor | None) -> ColumnElement[bool]:
    if cursor is None:
        return and_(True)
    last = tuple_(literal(cursor.created_at), literal(cursor.id))
    return tuple_(orders.c.placed_at, orders.c.id) < last


class SqlOrderRepository:
    def __init__(self, connection: AsyncConnection) -> None:
        self.connection = connection

    async def lock_buyer(self, user_id: UUID) -> None:
        await self.connection.execute(BUYER_LOCK, {"key": f"checkout:{user_id}"})

    async def live_usage(self, user_id: UUID, now: datetime) -> LiveUsage:
        live = and_(
            orders.c.buyer_user_id == user_id, orders.c.status == LIVE, orders.c.expires_at > now
        )
        count = await self.connection.scalar(select(func.count()).select_from(orders).where(live))
        rows = await self.connection.execute(
            select(order_lines.c.variant_id, func.sum(order_lines.c.quantity).label("units"))
            .join(orders, orders.c.id == order_lines.c.order_id)
            .where(live)
            .group_by(order_lines.c.variant_id)
        )
        return LiveUsage(int(count or 0), {row.variant_id: int(row.units) for row in rows})

    async def offers(self, store_id: UUID, variant_ids: Sequence[UUID]) -> Sequence[VariantOffer]:
        rows = await self.connection.execute(
            select(
                storefront_variants.c.variant_id,
                storefront_variants.c.label,
                storefront_variants.c.price_paise,
            ).where(
                storefront_variants.c.store_id == store_id,
                storefront_variants.c.variant_id.in_(variant_ids),
            )
        )
        return [VariantOffer(row.variant_id, row.label, row.price_paise) for row in rows]

    async def fee_bps(self, store_id: UUID) -> int | None:
        value = await self.connection.scalar(select(func.stores.checkout_fee_bps(store_id)))
        return None if value is None else int(value)

    async def add(self, order: Order) -> None:
        await self.connection.execute(
            insert(orders).values(
                id=order.id,
                store_id=order.store_id,
                buyer_user_id=order.placer.user_id,
                placed_by_role=order.placer.role.value,
                placed_by_store_id=order.placer.store_id,
                status=order.status.value,
                total_paise=order.total_paise,
                platform_fee_bps=order.platform_fee_bps,
                delivery_address=order.delivery.address,
                delivery_pin=order.delivery.pin,
                hold_id=order.hold_id,
                expires_at=order.expires_at,
                placed_at=order.placed_at,
                updated_at=order.updated_at,
            )
        )
        await self.connection.execute(
            insert(order_lines),
            [
                {
                    "order_id": order.id,
                    "position": position,
                    "store_id": order.store_id,
                    "variant_id": line.variant_id,
                    "label": line.label,
                    "quantity": line.quantity,
                    "unit_price_paise": line.unit_price_paise,
                }
                for position, line in enumerate(order.lines)
            ],
        )

    async def lines_of(self, order_ids: Sequence[UUID]) -> dict[UUID, tuple[PricedLine, ...]]:
        rows = await self.connection.execute(
            select(order_lines)
            .where(order_lines.c.order_id.in_(order_ids))
            .order_by(order_lines.c.order_id, order_lines.c.position)
        )
        grouped: dict[UUID, list[PricedLine]] = defaultdict(list)
        for row in rows:
            grouped[row.order_id].append(
                PricedLine(row.variant_id, row.label, row.quantity, row.unit_price_paise)
            )
        return {order_id: tuple(lines) for order_id, lines in grouped.items()}

    async def hydrate(self, rows: Sequence[Any]) -> list[Order]:
        lines = await self.lines_of([row.id for row in rows]) if rows else {}
        return [order_from_row(row, lines.get(row.id, ())) for row in rows]

    async def one(self, condition: ColumnElement[bool]) -> Order | None:
        row = (await self.connection.execute(select(orders).where(condition))).first()
        return None if row is None else (await self.hydrate([row]))[0]

    async def get(self, order_id: UUID) -> Order | None:
        return await self.one(orders.c.id == order_id)

    async def find_by_movement(self, movement_id: UUID) -> Order | None:
        return await self.one(
            or_(orders.c.hold_id == movement_id, orders.c.capture_id == movement_id)
        )

    async def transition(
        self, change: Transition, event_id: UUID, actor: ActorRole, now: datetime
    ) -> bool:
        values: dict[str, object] = {"status": change.target.value, "updated_at": now}
        if change.capture_id is not None:
            values["capture_id"] = change.capture_id
        if change.target is OrderStatus.DELIVERED:
            values["delivered_at"] = now
        if change.target in (OrderStatus.CANCELLED, OrderStatus.EXPIRED):
            values["cancel_reason"] = change.reason
        moved = await self.connection.execute(
            update(orders)
            .where(orders.c.id == change.order_id, orders.c.status == change.current.value)
            .values(**values)
            .returning(orders.c.store_id)
        )
        store_id = moved.scalar_one_or_none()
        if store_id is None:
            return False
        await self.connection.execute(
            insert(order_events).values(
                id=event_id,
                order_id=change.order_id,
                store_id=store_id,
                from_status=change.current.value,
                to_status=change.target.value,
                reason=change.reason,
                actor_role=actor.value,
                occurred_at=now,
            )
        )
        return True

    async def page(
        self, condition: ColumnElement[bool], limit: int, after: Cursor | None
    ) -> list[Order]:
        rows = (
            await self.connection.execute(
                select(orders)
                .where(condition, before(after))
                .order_by(orders.c.placed_at.desc(), orders.c.id.desc())
                .limit(limit + 1)
            )
        ).all()
        return await self.hydrate(rows)

    async def page_for_buyer(self, user_id: UUID, limit: int, after: Cursor | None) -> list[Order]:
        return await self.page(orders.c.buyer_user_id == user_id, limit, after)

    async def page_for_store(self, store_id: UUID, limit: int, after: Cursor | None) -> list[Order]:
        return await self.page(orders.c.store_id == store_id, limit, after)

    async def placers(
        self, condition: ColumnElement[bool], order: Any, limit: int
    ) -> list[Overdue]:
        rows = await self.connection.execute(
            select(
                orders.c.id,
                orders.c.placed_by_role,
                orders.c.buyer_user_id,
                orders.c.placed_by_store_id,
            )
            .where(condition)
            .order_by(order)
            .limit(limit)
        )
        return [Overdue(row.id, placer_from_row(row)) for row in rows]

    async def overdue(self, now: datetime, limit: int) -> list[Overdue]:
        due = and_(orders.c.status == LIVE, orders.c.expires_at <= now)
        return await self.placers(due, orders.c.expires_at, limit)

    async def delivered_before(self, cutoff: datetime, limit: int) -> list[Overdue]:
        due = and_(orders.c.status == OrderStatus.DELIVERED.value, orders.c.delivered_at <= cutoff)
        return await self.placers(due, orders.c.delivered_at, limit)

    async def completed_for_store(self, store_id: UUID, limit: int) -> list[Order]:
        rows = (
            await self.connection.execute(
                select(orders)
                .where(
                    orders.c.store_id == store_id,
                    orders.c.status == OrderStatus.COMPLETED.value,
                )
                .order_by(orders.c.placed_at, orders.c.id)
                .limit(limit)
            )
        ).all()
        return await self.hydrate(rows)

    async def stores_with_completed(self, limit: int) -> list[UUID]:
        rows = await self.connection.execute(
            select(orders.c.store_id)
            .where(orders.c.status == OrderStatus.COMPLETED.value)
            .group_by(orders.c.store_id)
            .order_by(orders.c.store_id)
            .limit(limit)
        )
        return [row.store_id for row in rows]
