from uuid import UUID

import pytest
from hypothesis import given
from hypothesis import strategies as st

from haatly.payments.domain.money import fee_of, refund_split
from haatly.payouts.domain.model import (
    InvalidPayoutError,
    OrderEarning,
    confirm_intent,
    earning_of,
    fail_intent,
    hold_intent,
    route_intent,
)
from haatly.platform.public import SystemClock, Uuid7Source

IDS = Uuid7Source(SystemClock())


def new_id() -> UUID:
    return IDS.new_id()


@given(
    st.integers(1, 10**9),
    st.integers(0, 10_000),
    st.lists(st.integers(1, 10**6), max_size=5),
)
def test_an_earning_is_what_the_seller_kept(gross: int, bps: int, amounts: list[int]) -> None:
    fee = fee_of(gross, bps)
    taken: list[tuple[int, int]] = []
    refunded = fee_refunded = 0
    for amount in amounts:
        if refunded + amount > gross:
            break
        split = refund_split(gross, fee, refunded, fee_refunded, amount)
        taken.append((amount, split.fee))
        refunded, fee_refunded = refunded + amount, fee_refunded + split.fee
    earning = earning_of(new_id(), gross, fee, taken)
    assert earning.amount_paise == (gross - fee) - sum(a - p for a, p in taken)
    assert earning.amount_paise >= 0


def test_an_earning_refuses_refunds_beyond_the_gross_or_the_kept_money() -> None:
    with pytest.raises(InvalidPayoutError):
        earning_of(new_id(), 100, 10, [(101, 10)])
    with pytest.raises(InvalidPayoutError):
        earning_of(new_id(), 11, 1, [(11, 0)])


def test_an_earning_refuses_a_fee_above_the_gross() -> None:
    with pytest.raises(InvalidPayoutError):
        earning_of(new_id(), 100, 101, [])


def test_the_bank_path_holds_then_confirms_or_voids() -> None:
    payout, store = new_id(), new_id()
    held = hold_intent(payout, store, 900)
    pending = held.transfers[0]
    assert pending.amount == 900
    confirmed = confirm_intent(new_id(), payout, store, 900)
    assert [t.kind.value for t in confirmed.transfers] == ["post_pending", "single"]
    assert confirmed.transfers[0].pending_id == pending.id
    voided = fail_intent(new_id(), payout, store, 900)
    assert voided.transfers[0].pending_id == pending.id
    assert voided.transfers[0].kind.value == "void_pending"


def test_the_route_path_moves_payable_back_to_the_gateway() -> None:
    intent = route_intent(new_id(), new_id(), 500)
    assert intent.transfers[0].amount == 500


@pytest.mark.parametrize("amount", [0, -1])
def test_a_payout_moves_money(amount: int) -> None:
    with pytest.raises(InvalidPayoutError):
        hold_intent(new_id(), new_id(), amount)
    with pytest.raises(InvalidPayoutError):
        route_intent(new_id(), new_id(), amount)


def test_earnings_add_up() -> None:
    earnings = [OrderEarning(new_id(), 10), OrderEarning(new_id(), 0)]
    assert sum(e.amount_paise for e in earnings) == 10
