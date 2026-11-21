from datetime import timedelta
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from haatly.inventory.public import (
    Holds,
    InvalidStockChangeError,
    Line,
    Movement,
    MovementKind,
    NotAStoreSellerError,
    OnHandProjection,
    SqlInventoryUnitOfWorkFactory,
    Stock,
    StockLevel,
    stock_account,
)
from haatly.ledger.public import (
    IntentApplier,
    IntentStatus,
    LedgerGateway,
    LedgerUnavailableError,
    Reconciler,
    SqlLedgerUnitOfWorkFactory,
)
from haatly.platform.public import (
    IDEMPOTENCY_HEADER,
    SYSTEM,
    ActorRole,
    SystemClock,
    TenantContext,
    Uuid7Source,
)
from tests.inventory.conftest import Shop, open_shop, project
from tests.world import Api, Seeder

pytestmark = pytest.mark.anyio

HOLD_SECONDS = 600


def receipts(shop: Shop) -> str:
    return f"/v1/seller/variants/{shop.variant.id}/stock/receipts"


def write_downs(shop: Shop) -> str:
    return f"/v1/seller/variants/{shop.variant.id}/stock/write-downs"


async def change(api: Api, path: str, shop: Shop, quantity: int, key: str) -> dict[str, object]:
    response = await api.call(
        "POST",
        path,
        token=shop.owner.token,
        json={"quantity": quantity},
        headers={IDEMPOTENCY_HEADER: key},
    )
    return {"status": response.status_code, "body": response.json()}


async def levels(api: Api, shop: Shop) -> list[dict[str, object]]:
    response = await api.call("GET", "/v1/seller/stock", token=shop.owner.token)
    assert response.status_code == 200, response.text
    body: list[dict[str, object]] = response.json()
    return body


async def movement_rows(engine: AsyncEngine, store_id: UUID) -> list[tuple[str, str]]:
    async with engine.begin() as connection:
        await connection.execute(text("SELECT set_config('app.role', 'system', true)"))
        rows = await connection.execute(
            text("SELECT kind, status FROM inventory.movements WHERE store_id = :s ORDER BY id"),
            {"s": store_id},
        )
        return [(row.kind, row.status) for row in rows]


async def test_a_seller_receives_and_writes_down_stock(
    api: Api, seeder: Seeder, app_engine: AsyncEngine
) -> None:
    shop = await open_shop(seeder, "weaver")
    received = await change(api, receipts(shop), shop, 5, "r-1")
    assert received["status"] == 201
    assert received["body"]["status"] == "applied"  # type: ignore[index]
    assert (await change(api, write_downs(shop), shop, 2, "w-1"))["status"] == 201
    refused = await change(api, write_downs(shop), shop, 4, "w-2")
    assert refused["status"] == 409
    assert refused["body"]["error"]["code"] == "insufficient_stock"  # type: ignore[index]
    assert await project(app_engine) == 3
    assert await levels(api, shop) == [
        {"variant_id": str(shop.variant.id), "on_hand": 3, "held": 0, "available": 3}
    ]
    assert await movement_rows(app_engine, shop.store.id) == [
        ("receipt", "applied"),
        ("write_down", "applied"),
        ("write_down", "rejected"),
    ]


async def test_a_repeated_receipt_is_replayed_not_counted_twice(
    api: Api, seeder: Seeder, app_engine: AsyncEngine
) -> None:
    shop = await open_shop(seeder, "weaver")
    first = await change(api, receipts(shop), shop, 3, "same-key")
    again = await change(api, receipts(shop), shop, 3, "same-key")
    assert first == again
    assert await project(app_engine) == 1
    assert await movement_rows(app_engine, shop.store.id) == [("receipt", "applied")]


async def test_another_stores_variant_and_a_buyer_get_404_and_change_nothing(
    api: Api, seeder: Seeder, app_engine: AsyncEngine
) -> None:
    victim, intruder = await open_shop(seeder, "victim"), await open_shop(seeder, "intruder")
    buyer = await seeder.user("buyer")
    foreign = await api.call(
        "POST",
        receipts(victim),
        token=intruder.owner.token,
        json={"quantity": 9},
        headers={IDEMPOTENCY_HEADER: "k"},
    )
    as_buyer = await api.call(
        "POST",
        receipts(victim),
        token=buyer.token,
        json={"quantity": 9},
        headers={IDEMPOTENCY_HEADER: "k"},
    )
    assert (foreign.status_code, foreign.json()["error"]["code"]) == (404, "not_found")
    assert as_buyer.status_code == 404
    assert await movement_rows(app_engine, victim.store.id) == []
    assert await movement_rows(app_engine, intruder.store.id) == []


class UnavailableLedger:
    async def apply(self, intent_id: UUID, context: TenantContext) -> IntentStatus:
        raise LedgerUnavailableError


async def test_a_receipt_waits_for_the_backstop_when_the_ledger_is_down(
    api: Api, seeder: Seeder, stock: Stock, app_engine: AsyncEngine
) -> None:
    shop = await open_shop(seeder, "weaver")
    api.app.state.stock = Stock(stock.uow_factory, UnavailableLedger(), stock.ids, stock.clock)
    pending = await change(api, receipts(shop), shop, 2, "k")
    assert pending["status"] == 202
    assert pending["body"]["status"] == "pending"  # type: ignore[index]
    assert await movement_rows(app_engine, shop.store.id) == [("receipt", "pending")]


async def test_only_a_seller_changes_or_reads_stock(seeder: Seeder, stock: Stock) -> None:
    buyer = TenantContext(ActorRole.BUYER, (await seeder.user("buyer")).user_id)
    with pytest.raises(NotAStoreSellerError):
        await stock.change(buyer, MovementKind.RECEIPT, Uuid7Source(SystemClock()).new_id(), 1)
    with pytest.raises(NotAStoreSellerError):
        await stock.levels(buyer)


async def hold_for(
    holds: Holds,
    factory: SqlInventoryUnitOfWorkFactory,
    buyer: TenantContext,
    shop: Shop,
    units: int,
) -> tuple[Movement, UUID]:
    async with factory(buyer) as uow:
        hold, intent = await holds.hold(
            uow, shop.store.id, (Line(shop.variant.id, units),), HOLD_SECONDS
        )
    return hold, intent.id


async def test_holds_captures_and_releases_move_the_ledger_and_the_projection(
    seeder: Seeder,
    stock: Stock,
    holds: Holds,
    applier: IntentApplier,
    inventory_uow_factory: SqlInventoryUnitOfWorkFactory,
    app_engine: AsyncEngine,
) -> None:
    shop = await open_shop(seeder, "weaver")
    buyer = TenantContext(ActorRole.BUYER, (await seeder.user("buyer")).user_id)
    await stock.change(shop.context, MovementKind.RECEIPT, shop.variant.id, 3)
    first, first_intent = await hold_for(holds, inventory_uow_factory, buyer, shop, 2)
    assert await applier.apply(first_intent, buyer) is IntentStatus.APPLIED
    await project(app_engine)
    assert await stock.levels(shop.context) == [StockLevel(shop.variant.id, 3, 2)]
    async with inventory_uow_factory(buyer) as uow:
        seen = await uow.movements.get(first.id)
        assert seen == first
        _, capture = await holds.capture(uow, first)
    assert await applier.apply(capture.id, buyer) is IntentStatus.APPLIED
    second, second_intent = await hold_for(holds, inventory_uow_factory, buyer, shop, 1)
    assert await applier.apply(second_intent, buyer) is IntentStatus.APPLIED
    async with inventory_uow_factory(buyer) as uow:
        _, release = await holds.release(uow, second, 0)
    assert await applier.apply(release.id, buyer) is IntentStatus.APPLIED
    _, too_many = await hold_for(holds, inventory_uow_factory, buyer, shop, 5)
    assert await applier.apply(too_many, buyer) is IntentStatus.REJECTED
    await project(app_engine)
    assert await stock.levels(shop.context) == [StockLevel(shop.variant.id, 1, 0)]


async def test_only_a_hold_can_be_captured_or_released(
    seeder: Seeder,
    stock: Stock,
    holds: Holds,
    inventory_uow_factory: SqlInventoryUnitOfWorkFactory,
) -> None:
    shop = await open_shop(seeder, "weaver")
    received = await stock.change(shop.context, MovementKind.RECEIPT, shop.variant.id, 1)
    async with inventory_uow_factory(SYSTEM) as uow:
        receipt = await uow.movements.get(received.movement_id)
        assert await uow.movements.get(Uuid7Source(SystemClock()).new_id()) is None
    assert receipt is not None
    async with inventory_uow_factory(SYSTEM) as uow:
        with pytest.raises(InvalidStockChangeError):
            await holds.capture(uow, receipt)
        with pytest.raises(InvalidStockChangeError):
            await holds.release(uow, receipt, 0)


async def test_the_reconciler_compares_on_hand_with_the_ledger(
    seeder: Seeder,
    stock: Stock,
    applier: IntentApplier,
    gateway: LedgerGateway,
    inventory_uow_factory: SqlInventoryUnitOfWorkFactory,
    app_engine: AsyncEngine,
) -> None:
    shop = await open_shop(seeder, "weaver")
    await stock.change(shop.context, MovementKind.RECEIPT, shop.variant.id, 4)
    await project(app_engine)
    projection = OnHandProjection(inventory_uow_factory)
    assert await projection.expected() == {stock_account(shop.variant.id).id: 4}
    reconciler = Reconciler(
        SqlLedgerUnitOfWorkFactory(app_engine),
        gateway,
        applier,
        SystemClock(),
        projections=(projection,),
        grace=timedelta(seconds=30),
    )
    assert await reconciler.compare_balances() == ()
    async with app_engine.begin() as connection:
        await connection.execute(text("SELECT set_config('app.role', 'system', true)"))
        await connection.execute(text("UPDATE inventory.stock_levels SET on_hand = on_hand + 1"))
    (mismatch,) = await reconciler.compare_balances()
    assert (mismatch.projection, mismatch.expected, mismatch.actual) == ("inventory.on_hand", 5, 4)


async def visible(engine: AsyncEngine, context: TenantContext, table: str) -> int:
    settings = context.settings()
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "SELECT set_config('app.role', :r, true), set_config('app.user_id', :u, true), "
                "set_config('app.store_id', :s, true)"
            ),
            {
                "r": settings["app.role"],
                "u": settings["app.user_id"],
                "s": settings["app.store_id"],
            },
        )
        statement = text(f"SELECT count(*) FROM inventory.{table}")  # noqa: S608
        return int((await connection.execute(statement)).scalar_one())


async def test_stock_rows_are_visible_to_their_store_and_their_creator_only(
    seeder: Seeder,
    stock: Stock,
    holds: Holds,
    applier: IntentApplier,
    inventory_uow_factory: SqlInventoryUnitOfWorkFactory,
    app_engine: AsyncEngine,
) -> None:
    shop, rival = await open_shop(seeder, "weaver"), await open_shop(seeder, "rival")
    buyer = TenantContext(ActorRole.BUYER, (await seeder.user("buyer")).user_id)
    stranger = TenantContext(ActorRole.BUYER, (await seeder.user("stranger")).user_id)
    await stock.change(shop.context, MovementKind.RECEIPT, shop.variant.id, 2)
    _, hold = await hold_for(holds, inventory_uow_factory, buyer, shop, 1)
    await applier.apply(hold, buyer)
    await project(app_engine)
    expected = {
        shop.context: (2, 2, 1),
        rival.context: (0, 0, 0),
        buyer: (1, 1, 0),
        stranger: (0, 0, 0),
    }
    for context, (movements, lines, stock_rows) in expected.items():
        assert await visible(app_engine, context, "movements") == movements
        assert await visible(app_engine, context, "movement_lines") == lines
        assert await visible(app_engine, context, "stock_levels") == stock_rows
    assert await stock.levels(rival.context) == []


@pytest.mark.parametrize("actor", ["rival seller", "buyer"])
async def test_nobody_records_a_receipt_for_another_store(
    seeder: Seeder,
    inventory_uow_factory: SqlInventoryUnitOfWorkFactory,
    ids: Uuid7Source,
    actor: str,
) -> None:
    shop, rival = await open_shop(seeder, "weaver"), await open_shop(seeder, "rival")
    buyer = TenantContext(ActorRole.BUYER, (await seeder.user("buyer")).user_id)
    context = rival.context if actor == "rival seller" else buyer
    forged = Movement(
        ids.new_id(), shop.store.id, MovementKind.RECEIPT, (Line(shop.variant.id, 9),)
    )
    with pytest.raises(DBAPIError, match="row-level security"):
        async with inventory_uow_factory(context) as uow:
            await uow.movements.add(forged, SystemClock().now())


async def test_a_broken_movement_is_a_database_error_not_a_missing_variant(
    inventory_uow_factory: SqlInventoryUnitOfWorkFactory, seeder: Seeder, ids: Uuid7Source
) -> None:
    shop = await open_shop(seeder, "weaver")
    capture_without_hold = Movement(ids.new_id(), shop.store.id, MovementKind.CAPTURE)
    with pytest.raises(IntegrityError, match="hold_only_when_resolving"):
        async with inventory_uow_factory(SYSTEM) as uow:
            await uow.movements.add(capture_without_hold, SystemClock().now())
