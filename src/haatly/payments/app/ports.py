from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol, Self
from uuid import UUID

from haatly.ordering.kernel import OrderingUnitOfWork, Placer
from haatly.payments.domain.model import PaymentStatus, RefundStatus
from haatly.platform.kernel import JsonObject, TenantContext


class ProviderUnavailableError(RuntimeError):
    pass


class ProviderRejectedError(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(f"the provider refused the request: {code}")
        self.code = code


class ProviderMismatchError(RuntimeError):
    pass


class RecordMissingError(LookupError):
    pass


def found[T](value: T | None) -> T:
    if value is None:
        raise RecordMissingError
    return value


@dataclass(frozen=True)
class ProviderOrder:
    id: str
    receipt: str
    amount_paise: int
    status: str


@dataclass(frozen=True)
class ProviderPayment:
    id: str
    order_id: str
    amount_paise: int
    status: str


@dataclass(frozen=True)
class ProviderRefund:
    id: str
    payment_id: str
    amount_paise: int
    status: str
    receipt: str | None


class PaymentProvider(Protocol):
    @property
    def key_id(self) -> str: ...

    async def create_order(self, amount_paise: int, receipt: str) -> ProviderOrder: ...

    async def order_by_receipt(self, receipt: str) -> ProviderOrder | None: ...

    async def order_payments(self, provider_order_id: str) -> Sequence[ProviderPayment]: ...

    async def create_refund(
        self, provider_payment_id: str, amount_paise: int, refund_id: str
    ) -> ProviderRefund: ...

    async def payment_refunds(self, provider_payment_id: str) -> Sequence[ProviderRefund]: ...

    async def payments_between(
        self, start: datetime, end: datetime
    ) -> Sequence[ProviderPayment]: ...


@dataclass(frozen=True)
class Payment:
    id: UUID
    order_id: UUID
    store_id: UUID
    placer: Placer
    amount_paise: int
    status: PaymentStatus
    created_at: datetime
    provider_order_id: str | None = None
    provider_payment_id: str | None = None
    captured_paise: int | None = None
    failure_reason: str | None = None
    fee_paise: int | None = None


@dataclass(frozen=True)
class Refund:
    id: UUID
    payment_id: UUID
    order_id: UUID
    store_id: UUID
    amount_paise: int
    reason: str
    status: RefundStatus
    provider_refund_id: str | None = None
    request_key: str = "full"
    return_id: UUID | None = None
    fee_paise: int | None = None


@dataclass(frozen=True)
class InboxEntry:
    id: UUID
    event_key: str
    payload: JsonObject
    status: str


@dataclass(frozen=True)
class DeadLetter:
    id: UUID
    event_key: str
    event_type: str | None
    error: str | None
    received_at: datetime


class ReturnStatus(StrEnum):
    REQUESTED = "requested"
    APPROVED = "approved"
    RECEIVED = "received"
    REFUNDED = "refunded"
    REJECTED = "rejected"


@dataclass(frozen=True)
class ReturnRequest:
    id: UUID
    order_id: UUID
    store_id: UUID
    placer: Placer
    status: ReturnStatus
    reason: str


class ReturnRepository(Protocol):
    async def add(self, request: ReturnRequest, now: datetime) -> None: ...

    async def get(self, return_id: UUID) -> ReturnRequest | None: ...

    async def for_order(self, order_id: UUID) -> ReturnRequest | None: ...

    async def move(
        self, return_id: UUID, current: ReturnStatus, target: ReturnStatus, now: datetime
    ) -> bool: ...


class SettlementRepository(Protocol):
    async def add(
        self, settlement_id: UUID, provider_id: str, net: int, fee: int, now: datetime
    ) -> UUID: ...


class PaymentRepository(Protocol):
    async def add(self, payment: Payment, now: datetime) -> None: ...

    async def get(self, payment_id: UUID) -> Payment | None: ...

    async def for_order(self, order_id: UUID) -> Payment | None: ...

    async def by_provider_order(self, provider_order_id: str) -> Payment | None: ...

    async def opened(self, payment_id: UUID, provider_order_id: str, now: datetime) -> bool: ...

    async def captured(
        self,
        payment_id: UUID,
        provider_payment_id: str,
        amount_paise: int,
        fee_paise: int,
        now: datetime,
    ) -> bool: ...

    async def failed(self, payment_id: UUID, reason: str, now: datetime) -> bool: ...

    async def by_provider_payment(self, provider_payment_id: str) -> Payment | None: ...

    async def captured_for_store(self, store_id: UUID) -> Sequence[Payment]: ...

    async def stores_with_captures(self, limit: int) -> Sequence[UUID]: ...

    async def awaiting(
        self, created_after: datetime, created_before: datetime, limit: int
    ) -> Sequence[Payment]: ...


class RefundRepository(Protocol):
    async def add(self, refund: Refund, now: datetime) -> None: ...

    async def get(self, refund_id: UUID) -> Refund | None: ...

    async def for_payment(self, payment_id: UUID) -> Sequence[Refund]: ...

    async def by_provider_id(self, provider_refund_id: str) -> Refund | None: ...

    async def for_key(self, payment_id: UUID, request_key: str) -> Refund | None: ...

    async def submitted_before(self, cutoff: datetime, limit: int) -> Sequence[Refund]: ...

    async def record_fee(self, refund_id: UUID, fee_paise: int, now: datetime) -> None: ...

    async def submitted(self, refund_id: UUID, provider_refund_id: str, now: datetime) -> bool: ...

    async def settle(
        self, refund_id: UUID, status: RefundStatus, reason: str | None, now: datetime
    ) -> bool: ...


class InboxRepository(Protocol):
    async def add(self, entry: InboxEntry, now: datetime) -> bool: ...

    async def get(self, entry_id: UUID) -> InboxEntry | None: ...

    async def mark(
        self, entry_id: UUID, status: str, event_type: str | None, error: str | None, now: datetime
    ) -> None: ...

    async def dead_lettered(self, limit: int) -> Sequence[DeadLetter]: ...


class PaymentRecords(Protocol):
    @property
    def payments(self) -> PaymentRepository: ...

    @property
    def refunds(self) -> RefundRepository: ...

    @property
    def inbox(self) -> InboxRepository: ...

    @property
    def returns(self) -> ReturnRepository: ...

    @property
    def settlements(self) -> SettlementRepository: ...


class PaymentsUnitOfWork(OrderingUnitOfWork, PaymentRecords, Protocol):
    async def __aenter__(self) -> Self: ...


class PaymentsUnitOfWorkFactory(Protocol):
    def __call__(self, context: TenantContext) -> PaymentsUnitOfWork: ...
