from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID

import pytest

from haatly.inventory.app.ports import Movement, StockLevel
from haatly.inventory.app.projection import MissingHoldError, project_settlement
from haatly.inventory.domain.model import Effect, Line, MovementKind
from haatly.platform.public import JsonObject, SystemClock, Uuid7Source

pytestmark = pytest.mark.anyio
NOW = datetime(2026, 11, 21, tzinfo=UTC)
IDS = Uuid7Source(SystemClock())


@dataclass
class FakeMovements:
    stored: dict[UUID, Movement] = field(default_factory=dict)
    status: dict[UUID, str] = field(default_factory=dict)

    async def add(self, movement: Movement, now: datetime) -> None:
        self.stored[movement.id] = movement
        self.status[movement.id] = "pending"

    async def get(self, movement_id: UUID) -> Movement | None:
        return self.stored.get(movement_id)

    async def settle(self, movement_id: UUID, status: str, code: str | None, now: datetime) -> bool:
        if self.status.get(movement_id) != "pending":
            return False
        self.status[movement_id] = status
        return True


@dataclass
class FakeLevels:
    levels: dict[UUID, Effect] = field(default_factory=dict)

    async def adjust(self, store_id: UUID, variant_id: UUID, effect: Effect, now: datetime) -> None:
        old = self.levels.get(variant_id, Effect(0, 0))
        self.levels[variant_id] = Effect(old.on_hand + effect.on_hand, old.held + effect.held)

    async def of_store(self, store_id: UUID) -> Sequence[StockLevel]:
        return []

    async def states(self, variant_ids: Sequence[UUID]) -> Mapping[UUID, str]:
        return {}

    async def on_hand_by_variant(self) -> Mapping[UUID, int]:
        return {}


@dataclass
class FakeRecords:
    movements: FakeMovements = field(default_factory=FakeMovements)
    levels: FakeLevels = field(default_factory=FakeLevels)


def settled(movement: Movement, status: str = "applied") -> JsonObject:
    return {
        "kind": f"inventory.{movement.kind.value}",
        "reference_id": str(movement.id),
        "status": status,
        "code": None if status == "applied" else "exceeds_credits",
    }


async def stored(records: FakeRecords, movement: Movement) -> Movement:
    await records.movements.add(movement, NOW)
    return movement


async def test_receipts_holds_captures_and_releases_move_the_levels() -> None:
    records, store, variant, other = FakeRecords(), IDS.new_id(), IDS.new_id(), IDS.new_id()
    receipt = await stored(
        records, Movement(IDS.new_id(), store, MovementKind.RECEIPT, (Line(variant, 5),))
    )
    lines = (Line(variant, 2), Line(other, 1))
    hold = await stored(records, Movement(IDS.new_id(), store, MovementKind.HOLD, lines))
    capture = await stored(
        records, Movement(IDS.new_id(), store, MovementKind.CAPTURE, hold_id=hold.id)
    )
    second = await stored(
        records, Movement(IDS.new_id(), store, MovementKind.HOLD, (Line(variant, 1),))
    )
    release = await stored(
        records,
        Movement(IDS.new_id(), store, MovementKind.RELEASE, hold_id=second.id, position=0),
    )
    for movement in (receipt, hold, capture, second, release):
        await project_settlement(records, settled(movement), NOW)
    assert records.levels.levels == {variant: Effect(3, 0), other: Effect(-1, 0)}


async def test_only_applied_inventory_settlements_count_and_only_once() -> None:
    records, store, variant = FakeRecords(), IDS.new_id(), IDS.new_id()
    receipt = await stored(
        records, Movement(IDS.new_id(), store, MovementKind.RECEIPT, (Line(variant, 4),))
    )
    refused = await stored(
        records, Movement(IDS.new_id(), store, MovementKind.WRITE_DOWN, (Line(variant, 9),))
    )
    await project_settlement(records, settled(receipt), NOW)
    await project_settlement(records, settled(receipt), NOW)
    await project_settlement(records, settled(refused, "rejected"), NOW)
    await project_settlement(
        records,
        {"kind": "payments.capture", "reference_id": str(receipt.id), "status": "applied"},
        NOW,
    )
    await project_settlement(
        records, settled(Movement(IDS.new_id(), store, MovementKind.RECEIPT)), NOW
    )
    assert records.levels.levels == {variant: Effect(4, 0)}
    assert records.movements.status[refused.id] == "rejected"


async def test_a_resolution_whose_hold_is_missing_is_an_error() -> None:
    records, store = FakeRecords(), IDS.new_id()
    orphan = await stored(
        records, Movement(IDS.new_id(), store, MovementKind.CAPTURE, hold_id=IDS.new_id())
    )
    with pytest.raises(MissingHoldError):
        await project_settlement(records, settled(orphan), NOW)
