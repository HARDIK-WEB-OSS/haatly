from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from haatly.inventory.app.ports import InventoryUnitOfWork, Movement
from haatly.inventory.domain.model import (
    InvalidStockChangeError,
    Line,
    MovementKind,
    capture_intent,
    hold_intent,
    release_intent,
    restock_intent,
)
from haatly.ledger.kernel import Intent, NewIntent, record_intent
from haatly.platform.kernel import Clock, IdSource


def held_lines(hold: Movement) -> tuple[Line, ...]:
    if hold.kind is not MovementKind.HOLD:
        raise InvalidStockChangeError("only a hold can be captured or released")
    return hold.lines


@dataclass
class Holds:
    ids: IdSource
    clock: Clock
    backstop: timedelta = timedelta(seconds=30)

    async def record(
        self, uow: InventoryUnitOfWork, movement: Movement, new: NewIntent
    ) -> tuple[Movement, Intent]:
        await uow.movements.add(movement, self.clock.now())
        return movement, await record_intent(uow, self.ids, self.clock, new, self.backstop)

    async def hold(
        self,
        uow: InventoryUnitOfWork,
        store_id: UUID,
        lines: tuple[Line, ...],
        timeout_seconds: int,
    ) -> tuple[Movement, Intent]:
        hold = Movement(self.ids.new_id(), store_id, MovementKind.HOLD, lines)
        return await self.record(uow, hold, hold_intent(hold.id, store_id, lines, timeout_seconds))

    async def capture(self, uow: InventoryUnitOfWork, hold: Movement) -> tuple[Movement, Intent]:
        lines = held_lines(hold)
        capture = Movement(self.ids.new_id(), hold.store_id, MovementKind.CAPTURE, hold_id=hold.id)
        new = capture_intent(capture.id, hold.id, hold.store_id, lines)
        return await self.record(uow, capture, new)

    async def release(
        self, uow: InventoryUnitOfWork, hold: Movement, position: int
    ) -> tuple[Movement, Intent]:
        lines = held_lines(hold)
        release = Movement(
            self.ids.new_id(),
            hold.store_id,
            MovementKind.RELEASE,
            hold_id=hold.id,
            position=position,
        )
        new = release_intent(release.id, hold.id, hold.store_id, lines, position)
        return await self.record(uow, release, new)

    async def restock(
        self, uow: InventoryUnitOfWork, store_id: UUID, lines: tuple[Line, ...]
    ) -> tuple[Movement, Intent]:
        restock = Movement(self.ids.new_id(), store_id, MovementKind.RESTOCK, lines)
        return await self.record(uow, restock, restock_intent(restock.id, store_id, lines))
