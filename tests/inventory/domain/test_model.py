from uuid import UUID

import pytest
from hypothesis import given
from hypothesis import strategies as st

from haatly.inventory.domain.model import (
    MAX_QUANTITY,
    Effect,
    InvalidStockChangeError,
    Line,
    MovementKind,
    capture_intent,
    effect_of,
    hold_intent,
    intent_kind,
    receipt_intent,
    release_intent,
    restock_intent,
    sold_account,
    stock_account,
    supply_account,
    write_down_intent,
)
from haatly.ledger.kernel import AccountFlag, Ledger, TransferKind
from haatly.platform.public import SystemClock, Uuid7Source

IDS = Uuid7Source(SystemClock())


def new_id() -> UUID:
    return IDS.new_id()


def test_accounts_are_derived_per_variant_and_per_store() -> None:
    store_id, variant_id = new_id(), new_id()
    stock = stock_account(variant_id)
    assert stock == stock_account(variant_id)
    assert stock.ledger is Ledger.INVENTORY
    assert stock.flags == frozenset({AccountFlag.DEBITS_MUST_NOT_EXCEED_CREDITS})
    assert supply_account(store_id).flags == frozenset()
    assert sold_account(store_id).flags == frozenset()
    assert len({stock.id, supply_account(store_id).id, sold_account(store_id).id}) == 3
    assert stock_account(new_id()).id != stock.id


@pytest.mark.parametrize("quantity", [0, -1, MAX_QUANTITY + 1])
def test_a_line_needs_a_quantity_in_range(quantity: int) -> None:
    with pytest.raises(InvalidStockChangeError):
        Line(new_id(), quantity)


def test_a_receipt_moves_units_from_the_store_supply_into_the_variant() -> None:
    movement_id, store_id, line = new_id(), new_id(), Line(new_id(), 7)
    intent = receipt_intent(movement_id, store_id, line)
    (transfer,) = intent.transfers
    assert (intent.kind, intent.reference_id) == ("inventory.receipt", movement_id)
    assert transfer.debit_account_id == supply_account(store_id).id
    assert transfer.credit_account_id == stock_account(line.variant_id).id
    assert (transfer.amount, transfer.kind) == (7, TransferKind.SINGLE)
    assert set(intent.accounts) == {supply_account(store_id), stock_account(line.variant_id)}
    assert receipt_intent(movement_id, store_id, line) == intent


def test_a_write_down_moves_units_back_to_the_supply() -> None:
    movement_id, store_id, line = new_id(), new_id(), Line(new_id(), 2)
    (transfer,) = write_down_intent(movement_id, store_id, line).transfers
    assert transfer.debit_account_id == stock_account(line.variant_id).id
    assert transfer.credit_account_id == supply_account(store_id).id
    assert transfer.amount == 2


def test_a_hold_is_one_pending_transfer_per_line_with_the_timeout() -> None:
    movement_id, store_id = new_id(), new_id()
    lines = (Line(new_id(), 1), Line(new_id(), 3))
    intent = hold_intent(movement_id, store_id, lines, timeout_seconds=600)
    assert intent.kind == "inventory.hold"
    assert [t.kind for t in intent.transfers] == [TransferKind.PENDING] * 2
    assert [t.timeout_seconds for t in intent.transfers] == [600, 600]
    assert [t.amount for t in intent.transfers] == [1, 3]
    assert {t.credit_account_id for t in intent.transfers} == {sold_account(store_id).id}
    assert [t.debit_account_id for t in intent.transfers] == [
        stock_account(line.variant_id).id for line in lines
    ]
    assert len(set(intent.transfer_ids)) == 2


@pytest.mark.parametrize("lines", [(), "duplicate"])
def test_a_hold_needs_distinct_variants(lines: object) -> None:
    variant_id = new_id()
    chosen = (Line(variant_id, 1), Line(variant_id, 2)) if lines == "duplicate" else ()
    with pytest.raises(InvalidStockChangeError):
        hold_intent(new_id(), new_id(), chosen, timeout_seconds=600)


def test_capture_posts_every_held_line_and_release_voids_one() -> None:
    hold_id, store_id = new_id(), new_id()
    lines = (Line(new_id(), 2), Line(new_id(), 5))
    hold = hold_intent(hold_id, store_id, lines, timeout_seconds=600)
    capture_id = new_id()
    capture = capture_intent(capture_id, hold_id, store_id, lines)
    assert (capture.kind, capture.reference_id) == ("inventory.capture", capture_id)
    assert [t.kind for t in capture.transfers] == [TransferKind.POST] * 2
    assert [t.pending_id for t in capture.transfers] == list(hold.transfer_ids)
    release_id = new_id()
    release = release_intent(release_id, hold_id, store_id, lines, position=1)
    (void,) = release.transfers
    assert (release.kind, void.kind, void.pending_id) == (
        "inventory.release",
        TransferKind.VOID,
        hold.transfer_ids[1],
    )
    with pytest.raises(InvalidStockChangeError):
        release_intent(new_id(), hold_id, store_id, lines, position=2)


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        (MovementKind.RECEIPT, Effect(on_hand=4, held=0)),
        (MovementKind.WRITE_DOWN, Effect(on_hand=-4, held=0)),
        (MovementKind.HOLD, Effect(on_hand=0, held=4)),
        (MovementKind.CAPTURE, Effect(on_hand=-4, held=-4)),
        (MovementKind.RELEASE, Effect(on_hand=0, held=-4)),
    ],
)
def test_each_movement_has_one_effect_on_the_projection(
    kind: MovementKind, expected: Effect
) -> None:
    assert effect_of(kind, 4) == expected
    assert intent_kind(kind) == f"inventory.{kind.value}"


@given(st.lists(st.sampled_from(list(MovementKind)), max_size=30), st.integers(1, 10))
def test_a_hold_then_its_capture_or_release_leaves_nothing_held(
    kinds: list[MovementKind], quantity: int
) -> None:
    held = 0
    for kind in kinds:
        if kind is MovementKind.HOLD:
            held += effect_of(kind, quantity).held
            settle = MovementKind.CAPTURE if len(kinds) % 2 else MovementKind.RELEASE
            held += effect_of(settle, quantity).held
    assert held == 0


def test_a_restock_moves_sold_units_back_to_each_variant() -> None:
    store, movement = new_id(), new_id()
    lines = (Line(new_id(), 2), Line(new_id(), 1))
    intent = restock_intent(movement, store, lines)
    assert intent.kind == "inventory.restock"
    assert [t.amount for t in intent.transfers] == [2, 1]
    assert {t.debit_account_id for t in intent.transfers} == {sold_account(store).id}
    assert effect_of(MovementKind.RESTOCK, 3) == Effect(on_hand=3, held=0)
    with pytest.raises(InvalidStockChangeError):
        restock_intent(movement, store, ())
    with pytest.raises(InvalidStockChangeError):
        restock_intent(movement, store, (lines[0], lines[0]))
