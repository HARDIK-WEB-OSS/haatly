from collections.abc import Mapping, Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from haatly.inventory.adapters.tables import movement_lines, movements, stock_levels
from haatly.inventory.app.ports import Movement, StockLevel, VariantNotInStoreError
from haatly.inventory.domain.model import Effect, Line, MovementKind

FOREIGN_KEY_VIOLATION = "23503"


def is_foreign_key_violation(error: IntegrityError) -> bool:
    return getattr(error.orig, "sqlstate", None) == FOREIGN_KEY_VIOLATION


class SqlMovementRepository:
    def __init__(self, connection: AsyncConnection) -> None:
        self.connection = connection

    async def add(self, movement: Movement, now: datetime) -> None:
        try:
            async with self.connection.begin_nested():
                await self.insert(movement, now)
        except IntegrityError as error:
            if is_foreign_key_violation(error):
                raise VariantNotInStoreError from error
            raise

    async def insert(self, movement: Movement, now: datetime) -> None:
        await self.connection.execute(
            insert(movements).values(
                id=movement.id,
                store_id=movement.store_id,
                kind=movement.kind.value,
                hold_id=movement.hold_id,
                position=movement.position,
                status="pending",
                actor_role=func.platform.actor_role(),
                actor_user_id=func.platform.actor_user_id(),
                created_at=now,
            )
        )
        if movement.lines:
            await self.connection.execute(
                insert(movement_lines),
                [
                    {
                        "movement_id": movement.id,
                        "position": position,
                        "store_id": movement.store_id,
                        "variant_id": line.variant_id,
                        "quantity": line.quantity,
                    }
                    for position, line in enumerate(movement.lines)
                ],
            )

    async def get(self, movement_id: UUID) -> Movement | None:
        row = (
            await self.connection.execute(select(movements).where(movements.c.id == movement_id))
        ).first()
        if row is None:
            return None
        lines = (
            await self.connection.execute(
                select(movement_lines.c.variant_id, movement_lines.c.quantity)
                .where(movement_lines.c.movement_id == movement_id)
                .order_by(movement_lines.c.position)
            )
        ).all()
        return Movement(
            id=row.id,
            store_id=row.store_id,
            kind=MovementKind(row.kind),
            lines=tuple(Line(line.variant_id, line.quantity) for line in lines),
            hold_id=row.hold_id,
            position=row.position,
        )

    async def settle(self, movement_id: UUID, status: str, code: str | None, now: datetime) -> bool:
        result = await self.connection.execute(
            update(movements)
            .where(movements.c.id == movement_id, movements.c.status == "pending")
            .values(status=status, result_code=code, settled_at=now)
        )
        return result.rowcount == 1


class SqlStockLevelRepository:
    def __init__(self, connection: AsyncConnection) -> None:
        self.connection = connection

    async def adjust(self, store_id: UUID, variant_id: UUID, effect: Effect, now: datetime) -> None:
        statement = insert(stock_levels).values(
            variant_id=variant_id,
            store_id=store_id,
            on_hand=effect.on_hand,
            held=effect.held,
            updated_at=now,
        )
        await self.connection.execute(
            statement.on_conflict_do_update(
                index_elements=[stock_levels.c.variant_id],
                set_={
                    "on_hand": stock_levels.c.on_hand + statement.excluded.on_hand,
                    "held": stock_levels.c.held + statement.excluded.held,
                    "updated_at": statement.excluded.updated_at,
                },
            )
        )

    async def of_store(self, store_id: UUID) -> Sequence[StockLevel]:
        rows = await self.connection.execute(
            select(stock_levels.c.variant_id, stock_levels.c.on_hand, stock_levels.c.held)
            .where(stock_levels.c.store_id == store_id)
            .order_by(stock_levels.c.variant_id)
        )
        return [StockLevel(row.variant_id, row.on_hand, row.held) for row in rows]

    async def states(self, variant_ids: Sequence[UUID]) -> Mapping[UUID, str]:
        rows = await self.connection.execute(
            text("SELECT variant_id, state FROM inventory.stock_states(:wanted)"),
            {"wanted": list(variant_ids)},
        )
        return {row.variant_id: row.state for row in rows}

    async def on_hand_by_variant(self) -> Mapping[UUID, int]:
        rows = await self.connection.execute(
            select(stock_levels.c.variant_id, stock_levels.c.on_hand)
        )
        return {row.variant_id: row.on_hand for row in rows}
