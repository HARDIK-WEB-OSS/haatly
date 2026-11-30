from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, Self
from uuid import UUID

from haatly.inventory.domain.model import Effect, Line, MovementKind
from haatly.ledger.kernel import IntentStatus, LedgerUnitOfWork
from haatly.platform.kernel import TenantContext


class VariantNotInStoreError(LookupError):
    pass


@dataclass(frozen=True)
class Movement:
    id: UUID
    store_id: UUID
    kind: MovementKind
    lines: tuple[Line, ...] = ()
    hold_id: UUID | None = None
    position: int | None = None


@dataclass(frozen=True)
class StockLevel:
    variant_id: UUID
    on_hand: int
    held: int

    @property
    def available(self) -> int:
        return self.on_hand - self.held


class MovementRepository(Protocol):
    async def add(self, movement: Movement, now: datetime) -> None: ...

    async def get(self, movement_id: UUID) -> Movement | None: ...

    async def settle(
        self, movement_id: UUID, status: str, code: str | None, now: datetime
    ) -> bool: ...


class StockLevelRepository(Protocol):
    async def adjust(
        self, store_id: UUID, variant_id: UUID, effect: Effect, now: datetime
    ) -> None: ...

    async def of_store(self, store_id: UUID) -> Sequence[StockLevel]: ...

    async def states(self, variant_ids: Sequence[UUID]) -> Mapping[UUID, str]: ...

    async def on_hand_by_variant(self) -> Mapping[UUID, int]: ...


class StockRecords(Protocol):
    @property
    def movements(self) -> MovementRepository: ...

    @property
    def levels(self) -> StockLevelRepository: ...


class InventoryUnitOfWork(LedgerUnitOfWork, StockRecords, Protocol):
    async def __aenter__(self) -> Self: ...


class InventoryUnitOfWorkFactory(Protocol):
    def __call__(self, context: TenantContext) -> InventoryUnitOfWork: ...


class IntentApplying(Protocol):
    async def apply(self, intent_id: UUID, context: TenantContext) -> IntentStatus: ...
