from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from haatly.inventory.app.ports import InventoryUnitOfWorkFactory
from haatly.inventory.domain.availability import StockState
from haatly.platform.kernel import TenantContext


@dataclass
class Availability:
    uow_factory: InventoryUnitOfWorkFactory

    async def states(
        self, context: TenantContext, variant_ids: Sequence[UUID]
    ) -> dict[UUID, StockState]:
        if not variant_ids:
            return {}
        async with self.uow_factory(context) as uow:
            found = await uow.levels.states(variant_ids)
        known = {variant_id: StockState(state) for variant_id, state in found.items()}
        return {
            variant_id: known.get(variant_id, StockState.OUT_OF_STOCK) for variant_id in variant_ids
        }
