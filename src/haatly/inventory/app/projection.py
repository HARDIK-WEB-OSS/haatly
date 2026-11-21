from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from haatly.inventory.app.ports import InventoryUnitOfWorkFactory, Movement, StockRecords
from haatly.inventory.domain.model import Line, effect_of, stock_account
from haatly.ledger.kernel import Balance, IntentStatus
from haatly.platform.kernel import SYSTEM, JsonObject

STOCK_LEVELS_CONSUMER = "inventory.stock_levels"
INTENT_PREFIX = "inventory."


class MissingHoldError(LookupError):
    pass


async def lines_moved(records: StockRecords, movement: Movement) -> tuple[Line, ...]:
    if movement.hold_id is None:
        return movement.lines
    hold = await records.movements.get(movement.hold_id)
    if hold is None:
        raise MissingHoldError(str(movement.hold_id))
    if movement.position is None:
        return hold.lines
    return hold.lines[movement.position : movement.position + 1]


async def project_settlement(records: StockRecords, payload: JsonObject, now: datetime) -> None:
    if not str(payload["kind"]).startswith(INTENT_PREFIX):
        return
    movement = await records.movements.get(UUID(str(payload["reference_id"])))
    if movement is None:
        return
    status = str(payload["status"])
    code = payload.get("code")
    settled = await records.movements.settle(
        movement.id, status, None if code is None else str(code), now
    )
    if not settled or status != IntentStatus.APPLIED.value:
        return
    for line in await lines_moved(records, movement):
        effect = effect_of(movement.kind, line.quantity)
        await records.levels.adjust(movement.store_id, line.variant_id, effect, now)


@dataclass
class OnHandProjection:
    uow_factory: InventoryUnitOfWorkFactory
    name: str = "inventory.on_hand"

    async def expected(self) -> Mapping[int, int]:
        async with self.uow_factory(SYSTEM) as uow:
            on_hand = await uow.levels.on_hand_by_variant()
        return {stock_account(variant).id: units for variant, units in on_hand.items()}

    def actual(self, balance: Balance) -> int:
        return balance.credits_posted - balance.debits_posted
