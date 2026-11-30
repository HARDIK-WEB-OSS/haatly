from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, Self
from uuid import UUID

from haatly.payments.kernel import PaymentsUnitOfWork
from haatly.payouts.domain.model import OrderEarning, PayoutStatus
from haatly.platform.kernel import TenantContext


@dataclass(frozen=True)
class Payout:
    id: UUID
    store_id: UUID
    status: PayoutStatus
    amount_paise: int
    provider_payout_id: str | None = None


@dataclass(frozen=True)
class PayoutRecord:
    id: UUID
    status: PayoutStatus
    amount_paise: int
    created_at: datetime
    orders: int


@dataclass(frozen=True)
class PayoutStatement:
    ready_paise: int
    ready_orders: int
    paid_out_paise: int
    payouts: tuple[PayoutRecord, ...]


@dataclass(frozen=True)
class ProviderPayout:
    id: str
    status: str


class PayoutGateway(Protocol):
    async def submit(
        self, payout_id: UUID, store_id: UUID, amount_paise: int
    ) -> ProviderPayout: ...


class PayoutRepository(Protocol):
    async def add(
        self, payout: Payout, earnings: Sequence[OrderEarning], now: datetime
    ) -> None: ...

    async def paid_orders(self, order_ids: Sequence[UUID]) -> set[UUID]: ...

    async def move(
        self,
        payout_id: UUID,
        current: PayoutStatus,
        target: PayoutStatus,
        provider_payout_id: str | None,
        now: datetime,
    ) -> bool: ...

    async def store_owner(self, store_id: UUID) -> UUID: ...

    async def held_for_store(self, store_id: UUID) -> int: ...

    async def for_store(self, store_id: UUID, limit: int) -> Sequence[PayoutRecord]: ...


class PayoutsUnitOfWork(PaymentsUnitOfWork, Protocol):
    @property
    def payouts(self) -> PayoutRepository: ...

    async def __aenter__(self) -> Self: ...


class PayoutsUnitOfWorkFactory(Protocol):
    def __call__(self, context: TenantContext) -> PayoutsUnitOfWork: ...
