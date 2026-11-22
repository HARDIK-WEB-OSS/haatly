from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from haatly.ledger.kernel import (
    AccountFlag,
    AccountSpec,
    Ledger,
    NewIntent,
    TransferKind,
    TransferSpec,
    derive_id,
    posting_of,
    voiding_of,
)

MAX_QUANTITY = 100_000
SUPPLY_CODE = 20
STOCK_CODE = 21
SOLD_CODE = 22
RECEIPT_CODE = 30
WRITE_DOWN_CODE = 31
HOLD_CODE = 32
RESTOCK_CODE = 33


class InvalidStockChangeError(ValueError):
    pass


class MovementKind(StrEnum):
    RECEIPT = "receipt"
    WRITE_DOWN = "write_down"
    HOLD = "hold"
    CAPTURE = "capture"
    RELEASE = "release"
    RESTOCK = "restock"


@dataclass(frozen=True)
class Line:
    variant_id: UUID
    quantity: int

    def __post_init__(self) -> None:
        if not 1 <= self.quantity <= MAX_QUANTITY:
            raise InvalidStockChangeError("quantity is out of range")


@dataclass(frozen=True)
class Effect:
    on_hand: int
    held: int


EFFECTS = {
    MovementKind.RECEIPT: Effect(on_hand=1, held=0),
    MovementKind.WRITE_DOWN: Effect(on_hand=-1, held=0),
    MovementKind.HOLD: Effect(on_hand=0, held=1),
    MovementKind.CAPTURE: Effect(on_hand=-1, held=-1),
    MovementKind.RELEASE: Effect(on_hand=0, held=-1),
    MovementKind.RESTOCK: Effect(on_hand=1, held=0),
}


def effect_of(kind: MovementKind, quantity: int) -> Effect:
    unit = EFFECTS[kind]
    return Effect(on_hand=unit.on_hand * quantity, held=unit.held * quantity)


def intent_kind(kind: MovementKind) -> str:
    return f"inventory.{kind.value}"


def stock_account(variant_id: UUID) -> AccountSpec:
    return AccountSpec(
        derive_id(variant_id, "inventory.account.stock"),
        Ledger.INVENTORY,
        STOCK_CODE,
        frozenset({AccountFlag.DEBITS_MUST_NOT_EXCEED_CREDITS}),
    )


def supply_account(store_id: UUID) -> AccountSpec:
    return AccountSpec(
        derive_id(store_id, "inventory.account.supply"), Ledger.INVENTORY, SUPPLY_CODE
    )


def sold_account(store_id: UUID) -> AccountSpec:
    return AccountSpec(derive_id(store_id, "inventory.account.sold"), Ledger.INVENTORY, SOLD_CODE)


def movement(
    kind: MovementKind, movement_id: UUID, transfer: TransferSpec, accounts: tuple[AccountSpec, ...]
) -> NewIntent:
    return NewIntent(intent_kind(kind), movement_id, (transfer,), accounts)


def receipt_intent(movement_id: UUID, store_id: UUID, line: Line) -> NewIntent:
    supply, stock = supply_account(store_id), stock_account(line.variant_id)
    transfer = TransferSpec(
        derive_id(movement_id, "inventory.receipt"),
        supply.id,
        stock.id,
        line.quantity,
        Ledger.INVENTORY,
        RECEIPT_CODE,
    )
    return movement(MovementKind.RECEIPT, movement_id, transfer, (supply, stock))


def write_down_intent(movement_id: UUID, store_id: UUID, line: Line) -> NewIntent:
    supply, stock = supply_account(store_id), stock_account(line.variant_id)
    transfer = TransferSpec(
        derive_id(movement_id, "inventory.write_down"),
        stock.id,
        supply.id,
        line.quantity,
        Ledger.INVENTORY,
        WRITE_DOWN_CODE,
    )
    return movement(MovementKind.WRITE_DOWN, movement_id, transfer, (supply, stock))


def held_transfers(
    hold_id: UUID, store_id: UUID, lines: tuple[Line, ...], timeout_seconds: int
) -> tuple[TransferSpec, ...]:
    if not lines or len({line.variant_id for line in lines}) != len(lines):
        raise InvalidStockChangeError("a hold needs distinct variants")
    sold = sold_account(store_id)
    return tuple(
        TransferSpec(
            derive_id(hold_id, f"inventory.hold.{position}"),
            stock_account(line.variant_id).id,
            sold.id,
            line.quantity,
            Ledger.INVENTORY,
            HOLD_CODE,
            TransferKind.PENDING,
            timeout_seconds=timeout_seconds,
        )
        for position, line in enumerate(lines)
    )


def hold_intent(
    hold_id: UUID, store_id: UUID, lines: tuple[Line, ...], timeout_seconds: int
) -> NewIntent:
    transfers = held_transfers(hold_id, store_id, lines, timeout_seconds)
    accounts = (sold_account(store_id), *(stock_account(line.variant_id) for line in lines))
    return NewIntent(intent_kind(MovementKind.HOLD), hold_id, transfers, accounts)


def capture_intent(
    capture_id: UUID, hold_id: UUID, store_id: UUID, lines: tuple[Line, ...]
) -> NewIntent:
    pending = held_transfers(hold_id, store_id, lines, timeout_seconds=0)
    posts = tuple(
        posting_of(transfer, derive_id(capture_id, f"inventory.capture.{position}"))
        for position, transfer in enumerate(pending)
    )
    return NewIntent(intent_kind(MovementKind.CAPTURE), capture_id, posts)


def release_intent(
    release_id: UUID, hold_id: UUID, store_id: UUID, lines: tuple[Line, ...], position: int
) -> NewIntent:
    pending = held_transfers(hold_id, store_id, lines, timeout_seconds=0)
    if not 0 <= position < len(pending):
        raise InvalidStockChangeError("the hold has no such line")
    void = voiding_of(pending[position], derive_id(release_id, "inventory.release"))
    return NewIntent(intent_kind(MovementKind.RELEASE), release_id, (void,))


def restock_intent(movement_id: UUID, store_id: UUID, lines: tuple[Line, ...]) -> NewIntent:
    if not lines or len({line.variant_id for line in lines}) != len(lines):
        raise InvalidStockChangeError("a restock needs distinct variants")
    sold = sold_account(store_id)
    transfers = tuple(
        TransferSpec(
            derive_id(movement_id, f"inventory.restock.{position}"),
            sold.id,
            stock_account(line.variant_id).id,
            line.quantity,
            Ledger.INVENTORY,
            RESTOCK_CODE,
        )
        for position, line in enumerate(lines)
    )
    accounts = (sold, *(stock_account(line.variant_id) for line in lines))
    return NewIntent(intent_kind(MovementKind.RESTOCK), movement_id, transfers, accounts)
