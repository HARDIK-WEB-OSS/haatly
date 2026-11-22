from uuid import UUID, uuid4

import pytest
from hypothesis import given
from hypothesis import strategies as st

from haatly.ordering.domain.model import (
    MAX_LINE_UNITS,
    MAX_LINES,
    MAX_LIVE_ORDERS,
    MAX_VARIANT_UNITS,
    TRANSITIONS,
    CaptureOutcome,
    CheckoutLine,
    Delivery,
    InvalidCheckoutError,
    InvalidTransitionError,
    LimitReachedError,
    OrderStatus,
    PricedLine,
    capture_outcome,
    check_limits,
    checkout_lines,
    move,
    total_of,
)

S = OrderStatus


def test_every_legal_transition_from_adr_0010_and_no_other() -> None:
    expected = {
        (S.PENDING_PAYMENT, S.PAID),
        (S.PENDING_PAYMENT, S.EXPIRED),
        (S.PENDING_PAYMENT, S.CANCELLED),
        (S.PENDING_PAYMENT, S.REFUND_PENDING),
        (S.EXPIRED, S.REFUND_PENDING),
        (S.CANCELLED, S.REFUND_PENDING),
        (S.PAID, S.SHIPPED),
        (S.PAID, S.REFUND_PENDING),
        (S.SHIPPED, S.DELIVERED),
        (S.REFUND_PENDING, S.REFUNDED),
        (S.DELIVERED, S.RETURN_REQUESTED),
        (S.DELIVERED, S.COMPLETED),
        (S.RETURN_REQUESTED, S.REFUND_PENDING),
        (S.RETURN_REQUESTED, S.COMPLETED),
    }
    assert {(a, b) for a, targets in TRANSITIONS.items() for b in targets} == expected


@pytest.mark.parametrize("current", list(OrderStatus))
@pytest.mark.parametrize("target", list(OrderStatus))
def test_move_accepts_exactly_the_table(current: OrderStatus, target: OrderStatus) -> None:
    if target in TRANSITIONS.get(current, frozenset()):
        assert move(current, target) is target
    else:
        with pytest.raises(InvalidTransitionError):
            move(current, target)


def line(quantity: int, variant: UUID | None = None) -> CheckoutLine:
    return CheckoutLine(variant or uuid4(), quantity)


@pytest.mark.parametrize("quantity", [0, -1, MAX_LINE_UNITS + 1])
def test_a_line_holds_one_to_ten_units(quantity: int) -> None:
    with pytest.raises(InvalidCheckoutError):
        line(quantity)


def test_a_line_rejects_a_bool_quantity() -> None:
    with pytest.raises(InvalidCheckoutError):
        CheckoutLine(uuid4(), True)


def test_checkout_lines_need_distinct_variants_and_at_most_twenty() -> None:
    variant = uuid4()
    with pytest.raises(InvalidCheckoutError):
        checkout_lines([line(1, variant), line(2, variant)])
    with pytest.raises(InvalidCheckoutError):
        checkout_lines([])
    with pytest.raises(InvalidCheckoutError):
        checkout_lines([line(1) for _ in range(MAX_LINES + 1)])
    lines = [line(1) for _ in range(MAX_LINES)]
    assert checkout_lines(lines) == tuple(lines)


def test_limits_allow_up_to_three_live_orders() -> None:
    check_limits((line(1),), MAX_LIVE_ORDERS - 1, {})
    with pytest.raises(LimitReachedError, match="live orders"):
        check_limits((line(1),), MAX_LIVE_ORDERS, {})


def test_limits_count_units_per_variant_across_live_orders() -> None:
    variant = uuid4()
    check_limits((line(4, variant),), 0, {variant: MAX_VARIANT_UNITS - 4})
    with pytest.raises(LimitReachedError, match="units"):
        check_limits((line(5, variant),), 0, {variant: MAX_VARIANT_UNITS - 4})
    check_limits((line(10),), 0, {variant: MAX_VARIANT_UNITS})


@given(st.lists(st.tuples(st.integers(1, 10), st.integers(1, 10_000_000)), min_size=1, max_size=20))
def test_total_is_the_exact_integer_sum(pairs: list[tuple[int, int]]) -> None:
    lines = [PricedLine(uuid4(), "v", quantity, price) for quantity, price in pairs]
    total = total_of(lines)
    assert isinstance(total, int)
    assert total == sum(quantity * price for quantity, price in pairs)


def test_a_priced_line_needs_a_positive_integer_price() -> None:
    for price in (0, -5, True):
        with pytest.raises(InvalidCheckoutError):
            PricedLine(uuid4(), "v", 1, price)


@pytest.mark.parametrize("pin", ["560001", "110001", "999999"])
def test_delivery_accepts_six_digit_pins(pin: str) -> None:
    assert Delivery("12 MG Road, Bengaluru", pin).pin == pin


@pytest.mark.parametrize("pin", ["060001", "56000", "5600011", "56000a", "", chr(0xFF15) + "60001"])
def test_delivery_rejects_other_pins(pin: str) -> None:
    with pytest.raises(InvalidCheckoutError):
        Delivery("12 MG Road", pin)


@pytest.mark.parametrize("address", ["", "x" * 501])
def test_delivery_address_is_one_to_five_hundred_characters(address: str) -> None:
    with pytest.raises(InvalidCheckoutError):
        Delivery(address, "560001")


@pytest.mark.parametrize(
    ("status", "amount_ok", "expected"),
    [
        (S.PENDING_PAYMENT, True, CaptureOutcome.PAY),
        (S.PENDING_PAYMENT, False, CaptureOutcome.REFUND),
        (S.EXPIRED, True, CaptureOutcome.REFUND),
        (S.CANCELLED, True, CaptureOutcome.REFUND),
        (S.PAID, True, CaptureOutcome.ALREADY_DONE),
        (S.SHIPPED, True, CaptureOutcome.ALREADY_DONE),
        (S.DELIVERED, True, CaptureOutcome.ALREADY_DONE),
        (S.REFUND_PENDING, True, CaptureOutcome.ALREADY_DONE),
        (S.REFUNDED, True, CaptureOutcome.ALREADY_DONE),
    ],
)
def test_capture_outcome(status: OrderStatus, amount_ok: bool, expected: CaptureOutcome) -> None:
    assert capture_outcome(status, amount_matches=amount_ok) is expected
