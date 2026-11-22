from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, Self
from uuid import UUID

from haatly.inventory.kernel import InventoryUnitOfWork
from haatly.ordering.domain.model import Delivery, OrderStatus, PricedLine
from haatly.platform.kernel import ActorRole, Cursor, TenantContext


class OrderNotFoundError(LookupError):
    pass


class NotAllowedToBuyError(PermissionError):
    pass


@dataclass(frozen=True)
class Placer:
    role: ActorRole
    user_id: UUID
    store_id: UUID | None

    @property
    def context(self) -> TenantContext:
        return TenantContext(self.role, self.user_id, self.store_id)


@dataclass(frozen=True)
class Order:
    id: UUID
    store_id: UUID
    placer: Placer
    status: OrderStatus
    total_paise: int
    platform_fee_bps: int
    delivery: Delivery
    hold_id: UUID
    expires_at: datetime
    placed_at: datetime
    updated_at: datetime
    lines: tuple[PricedLine, ...]
    capture_id: UUID | None = None
    cancel_reason: str | None = None
    delivered_at: datetime | None = None


@dataclass(frozen=True)
class VariantOffer:
    variant_id: UUID
    label: str
    price_paise: int | None


@dataclass(frozen=True)
class LiveUsage:
    orders: int
    units: Mapping[UUID, int]


@dataclass(frozen=True)
class Transition:
    order_id: UUID
    current: OrderStatus
    target: OrderStatus
    reason: str | None = None
    capture_id: UUID | None = None


@dataclass(frozen=True)
class Overdue:
    order_id: UUID
    placer: Placer


class OrderRepository(Protocol):
    async def lock_buyer(self, user_id: UUID) -> None: ...

    async def live_usage(self, user_id: UUID, now: datetime) -> LiveUsage: ...

    async def offers(
        self, store_id: UUID, variant_ids: Sequence[UUID]
    ) -> Sequence[VariantOffer]: ...

    async def fee_bps(self, store_id: UUID) -> int | None: ...

    async def add(self, order: Order) -> None: ...

    async def get(self, order_id: UUID) -> Order | None: ...

    async def find_by_movement(self, movement_id: UUID) -> Order | None: ...

    async def transition(
        self, change: Transition, event_id: UUID, actor: ActorRole, now: datetime
    ) -> bool: ...

    async def page_for_buyer(
        self, user_id: UUID, limit: int, after: Cursor | None
    ) -> Sequence[Order]: ...

    async def page_for_store(
        self, store_id: UUID, limit: int, after: Cursor | None
    ) -> Sequence[Order]: ...

    async def overdue(self, now: datetime, limit: int) -> Sequence[Overdue]: ...

    async def delivered_before(self, cutoff: datetime, limit: int) -> Sequence[Overdue]: ...

    async def completed_for_store(self, store_id: UUID, limit: int) -> Sequence[Order]: ...

    async def stores_with_completed(self, limit: int) -> Sequence[UUID]: ...


class OrderRecords(Protocol):
    @property
    def orders(self) -> OrderRepository: ...


class OrderingUnitOfWork(InventoryUnitOfWork, OrderRecords, Protocol):
    async def __aenter__(self) -> Self: ...


class OrderingUnitOfWorkFactory(Protocol):
    def __call__(self, context: TenantContext) -> OrderingUnitOfWork: ...
