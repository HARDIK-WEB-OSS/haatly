from collections import defaultdict
from dataclasses import dataclass, field
from uuid import UUID

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from haatly.ledger.public import AccountFlag, NewIntent
from haatly.ordering.domain.model import move
from haatly.ordering.public import InvalidTransitionError, OrderStatus
from haatly.payments.domain.money import (
    AccountCode,
    InvalidMoneyError,
    capture_intent,
    fee_of,
    platform_account,
    refund_intent,
    refund_split,
    seller_payable,
    settlement_intent,
)
from haatly.platform.public import SystemClock, Uuid7Source

STORE = UUID("01900000-0000-7000-8000-0000000000aa")
IDS = Uuid7Source(SystemClock())


def new_id() -> UUID:
    return IDS.new_id()


class Overdraft(AssertionError):
    pass


@dataclass
class Books:
    debits: dict[int, int] = field(default_factory=lambda: defaultdict(int))
    credits: dict[int, int] = field(default_factory=lambda: defaultdict(int))
    guarded: set[int] = field(default_factory=set)

    def post(self, intent: NewIntent) -> None:
        for account in intent.accounts:
            if AccountFlag.DEBITS_MUST_NOT_EXCEED_CREDITS in account.flags:
                self.guarded.add(account.id)
        trial_debits = dict(self.debits)
        for transfer in intent.transfers:
            trial_debits[transfer.debit_account_id] = (
                trial_debits.get(transfer.debit_account_id, 0) + transfer.amount
            )
        for guarded in self.guarded:
            incoming = sum(t.amount for t in intent.transfers if t.credit_account_id == guarded)
            if trial_debits.get(guarded, 0) > self.credits[guarded] + incoming:
                raise Overdraft(guarded)
        for transfer in intent.transfers:
            self.debits[transfer.debit_account_id] += transfer.amount
            self.credits[transfer.credit_account_id] += transfer.amount

    def balance(self, account: int) -> int:
        return self.credits[account] - self.debits[account]


@dataclass
class Order:
    gross: int
    fee: int
    status: OrderStatus = OrderStatus.PENDING_PAYMENT
    refunded: int = 0
    fee_refunded: int = 0
    settled: int = 0
    refunds: int = 0

    def go(self, target: OrderStatus) -> None:
        self.status = move(self.status, target)


Step = tuple[str, int]
steps = st.lists(
    st.tuples(
        st.sampled_from(["partial", "full", "return", "settle", "ship", "deliver"]),
        st.integers(1, 10_000_000),
    ),
    max_size=12,
)


def refund(books: Books, order: Order, amount: int) -> None:
    split = refund_split(order.gross, order.fee, order.refunded, order.fee_refunded, amount)
    order.refunds += 1
    books.post(refund_intent(new_id(), STORE, split))
    order.refunded += amount
    order.fee_refunded += split.fee


def apply(books: Books, order: Order, step: Step) -> None:
    kind, value = step
    remaining = order.gross - order.refunded
    if kind == "partial" and remaining > 1 and order.status is OrderStatus.PAID:
        refund(books, order, 1 + value % (remaining - 1))
    elif kind == "full" and remaining > 0 and order.status is OrderStatus.PAID:
        order.go(OrderStatus.REFUND_PENDING)
        refund(books, order, remaining)
        order.go(OrderStatus.REFUNDED)
    elif kind == "return" and remaining > 0 and order.status is OrderStatus.DELIVERED:
        order.go(OrderStatus.RETURN_REQUESTED)
        order.go(OrderStatus.REFUND_PENDING)
        refund(books, order, remaining)
        order.go(OrderStatus.REFUNDED)
    elif kind == "settle" and order.settled < order.gross:
        portion = 1 + value % (order.gross - order.settled)
        gateway_fee = portion * 2 // 100
        books.post(settlement_intent(new_id(), portion - gateway_fee, gateway_fee))
        order.settled += portion
    elif kind == "ship" and order.status is OrderStatus.PAID:
        order.go(OrderStatus.SHIPPED)
    elif kind == "deliver" and order.status is OrderStatus.SHIPPED:
        order.go(OrderStatus.DELIVERED)


def check(books: Books, order: Order) -> None:
    every = set(books.debits) | set(books.credits)
    assert sum(books.balance(account) for account in every) == 0
    for account in books.guarded:
        assert books.balance(account) >= 0
    payable = books.balance(seller_payable(STORE).id)
    revenue = books.balance(platform_account(AccountCode.PLATFORM_REVENUE).id)
    assert payable == (order.gross - order.fee) - (order.refunded - order.fee_refunded)
    assert revenue == order.fee - order.fee_refunded
    assert 0 <= order.fee_refunded <= order.fee
    assert order.refunded <= order.gross
    if order.refunded == order.gross:
        assert (payable, revenue) == (0, 0)
    receivable = books.balance(platform_account(AccountCode.GATEWAY_RECEIVABLE).id)
    assert receivable == order.refunded + order.settled - order.gross


@example(gross=425, fee_bps=1906, events=[("partial", 160643), ("partial", 409), ("partial", 16)])
@settings(max_examples=300, deadline=None)
@given(st.integers(1, 100_000_000), st.integers(0, 10_000), steps)
def test_random_money_events_keep_every_account_consistent(
    gross: int, fee_bps: int, events: list[Step]
) -> None:
    books = Books()
    order = Order(gross, fee_of(gross, fee_bps))
    order.go(OrderStatus.PAID)
    books.post(capture_intent(new_id(), STORE, gross, order.fee))
    check(books, order)
    for event in events:
        apply(books, order, event)
        check(books, order)


@given(st.integers(1, 10**9), st.integers(0, 10_000))
def test_the_fee_is_a_floor_of_basis_points(gross: int, bps: int) -> None:
    fee = fee_of(gross, bps)
    assert fee * 10_000 <= gross * bps < (fee + 1) * 10_000


@pytest.mark.parametrize(
    "args",
    [
        (100, 10, 0, 0, 0),
        (100, 10, 90, 9, 11),
        (-1, 0, 0, 0, 1),
        (100, 10, 0, 0, True),
        (100, 10, 50, 9, 10),
        (100, 1000, 0, 0, 1),
    ],
)
def test_impossible_refunds_are_refused(args: tuple[int, int, int, int, int]) -> None:
    with pytest.raises(InvalidMoneyError):
        refund_split(*args)


@pytest.mark.parametrize("bps", [-1, 10_001, True])
def test_impossible_fees_are_refused(bps: int) -> None:
    with pytest.raises(InvalidMoneyError):
        fee_of(100, bps)


def test_an_intent_must_move_money() -> None:
    with pytest.raises(InvalidMoneyError):
        settlement_intent(new_id(), 0, 0)


def test_a_seller_cannot_refund_more_than_it_holds() -> None:
    books = Books()
    books.post(capture_intent(new_id(), STORE, 1000, 100))
    split = refund_split(1000, 100, 0, 0, 1000)
    books.post(refund_intent(new_id(), STORE, split))
    with pytest.raises(Overdraft):
        books.post(refund_intent(new_id(), STORE, split))


def test_illegal_order_moves_are_refused() -> None:
    with pytest.raises(InvalidTransitionError):
        move(OrderStatus.REFUNDED, OrderStatus.PAID)
