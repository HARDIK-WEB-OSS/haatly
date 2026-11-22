import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from uuid import UUID

MAX_LINE_UNITS = 10
MAX_VARIANT_UNITS = 10
MAX_LIVE_ORDERS = 3
MAX_LINES = 20
MAX_ADDRESS_LENGTH = 500
RETURN_WINDOW = timedelta(days=7)
PIN_PATTERN = re.compile(r"[1-9][0-9]{5}", re.ASCII)


class InvalidCheckoutError(ValueError):
    pass


class LimitReachedError(ValueError):
    pass


class InvalidTransitionError(ValueError):
    pass


class OrderStatus(StrEnum):
    PENDING_PAYMENT = "pending_payment"
    PAID = "paid"
    EXPIRED = "expired"
    CANCELLED = "cancelled"
    REFUND_PENDING = "refund_pending"
    REFUNDED = "refunded"
    SHIPPED = "shipped"
    DELIVERED = "delivered"
    RETURN_REQUESTED = "return_requested"
    COMPLETED = "completed"


S = OrderStatus
TRANSITIONS: Mapping[OrderStatus, frozenset[OrderStatus]] = {
    S.PENDING_PAYMENT: frozenset({S.PAID, S.EXPIRED, S.CANCELLED, S.REFUND_PENDING}),
    S.EXPIRED: frozenset({S.REFUND_PENDING}),
    S.CANCELLED: frozenset({S.REFUND_PENDING}),
    S.PAID: frozenset({S.SHIPPED, S.REFUND_PENDING}),
    S.SHIPPED: frozenset({S.DELIVERED}),
    S.DELIVERED: frozenset({S.RETURN_REQUESTED, S.COMPLETED}),
    S.RETURN_REQUESTED: frozenset({S.REFUND_PENDING, S.COMPLETED}),
    S.REFUND_PENDING: frozenset({S.REFUNDED}),
}


def move(current: OrderStatus, target: OrderStatus) -> OrderStatus:
    if target not in TRANSITIONS.get(current, frozenset()):
        raise InvalidTransitionError(f"{current} cannot become {target}")
    return target


def is_quantity(value: object, upper: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= upper


@dataclass(frozen=True)
class CheckoutLine:
    variant_id: UUID
    quantity: int

    def __post_init__(self) -> None:
        if not is_quantity(self.quantity, MAX_LINE_UNITS):
            raise InvalidCheckoutError("a line holds 1 to 10 units")


def checkout_lines(lines: Sequence[CheckoutLine]) -> tuple[CheckoutLine, ...]:
    if not 1 <= len(lines) <= MAX_LINES:
        raise InvalidCheckoutError("an order has 1 to 20 lines")
    if len({line.variant_id for line in lines}) != len(lines):
        raise InvalidCheckoutError("each variant appears on one line")
    return tuple(lines)


def check_limits(
    lines: Iterable[CheckoutLine], live_orders: int, live_units: Mapping[UUID, int]
) -> None:
    if live_orders >= MAX_LIVE_ORDERS:
        raise LimitReachedError("at most 3 live orders at a time")
    for line in lines:
        if live_units.get(line.variant_id, 0) + line.quantity > MAX_VARIANT_UNITS:
            raise LimitReachedError("at most 10 units of one variant across live orders")


@dataclass(frozen=True)
class PricedLine:
    variant_id: UUID
    label: str
    quantity: int
    unit_price_paise: int

    def __post_init__(self) -> None:
        if not is_quantity(self.unit_price_paise, 10**15):
            raise InvalidCheckoutError("a price is a positive number of paise")

    @property
    def amount_paise(self) -> int:
        return self.quantity * self.unit_price_paise


def total_of(lines: Iterable[PricedLine]) -> int:
    return sum((line.amount_paise for line in lines), 0)


@dataclass(frozen=True)
class Delivery:
    address: str
    pin: str

    def __post_init__(self) -> None:
        if not 1 <= len(self.address) <= MAX_ADDRESS_LENGTH:
            raise InvalidCheckoutError("the address is 1 to 500 characters")
        if PIN_PATTERN.fullmatch(self.pin) is None:
            raise InvalidCheckoutError("the PIN code is six digits")


class CaptureOutcome(StrEnum):
    PAY = "pay"
    REFUND = "refund"
    ALREADY_DONE = "already_done"


LATE = frozenset({S.EXPIRED, S.CANCELLED})


def capture_outcome(status: OrderStatus, *, amount_matches: bool) -> CaptureOutcome:
    if status is S.PENDING_PAYMENT:
        return CaptureOutcome.PAY if amount_matches else CaptureOutcome.REFUND
    if status in LATE:
        return CaptureOutcome.REFUND
    return CaptureOutcome.ALREADY_DONE
