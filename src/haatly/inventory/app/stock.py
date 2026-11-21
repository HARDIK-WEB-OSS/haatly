from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from haatly.inventory.app.ports import (
    IntentApplying,
    InventoryUnitOfWorkFactory,
    Movement,
    StockLevel,
)
from haatly.inventory.domain.model import (
    Line,
    MovementKind,
    receipt_intent,
    write_down_intent,
)
from haatly.ledger.kernel import IntentStatus, LedgerUnavailableError, NewIntent, record_intent
from haatly.platform.kernel import ActorRole, Clock, IdSource, TenantContext

SELLER_CHANGES = {
    MovementKind.RECEIPT: receipt_intent,
    MovementKind.WRITE_DOWN: write_down_intent,
}


class NotAStoreSellerError(PermissionError):
    pass


@dataclass(frozen=True)
class StockChange:
    movement_id: UUID
    kind: MovementKind
    line: Line
    status: IntentStatus


def store_of(context: TenantContext) -> UUID:
    if context.role is not ActorRole.SELLER or context.store_id is None:
        raise NotAStoreSellerError
    return context.store_id


@dataclass
class Stock:
    uow_factory: InventoryUnitOfWorkFactory
    applier: IntentApplying
    ids: IdSource
    clock: Clock
    backstop: timedelta = timedelta(seconds=30)

    async def change(
        self, context: TenantContext, kind: MovementKind, variant_id: UUID, quantity: int
    ) -> StockChange:
        store_id = store_of(context)
        line = Line(variant_id, quantity)
        movement = Movement(self.ids.new_id(), store_id, kind, (line,))
        new: NewIntent = SELLER_CHANGES[kind](movement.id, store_id, line)
        async with self.uow_factory(context) as uow:
            await uow.movements.add(movement, self.clock.now())
            intent = await record_intent(uow, self.ids, self.clock, new, self.backstop)
        return StockChange(movement.id, kind, line, await self.apply(intent.id, context))

    async def apply(self, intent_id: UUID, context: TenantContext) -> IntentStatus:
        try:
            return await self.applier.apply(intent_id, context)
        except LedgerUnavailableError:
            return IntentStatus.PENDING

    async def levels(self, context: TenantContext) -> Sequence[StockLevel]:
        store_id = store_of(context)
        async with self.uow_factory(context) as uow:
            return await uow.levels.of_store(store_id)
