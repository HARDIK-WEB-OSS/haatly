import json
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import anyio
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from haatly.ordering.public import EXPIRE_ORDER_JOB, EXPIRE_SWEEP_JOB, OrderStatus
from haatly.payments.public import CheckoutResult, Poller
from haatly.platform.public import ActorRole, FrozenClock, Job, SystemClock
from haatly.services import Commerce
from haatly.stores.public import PriceVisibility, StoreStatus
from tests.payments.conftest import (
    SHORT_HOLD_SECONDS,
    Driver,
    Shop,
    check_out,
    checkout_body,
    count,
    fake_of,
    open_shop,
    order_status,
    place_short,
    run_job,
    send_webhook,
)
from tests.world import Actor, Api, Seeder

pytestmark = pytest.mark.anyio

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
SECRET = "whsec_test_0123456789"


def captured(provider_order_id: str, payment_id: str, amount: int) -> bytes:
    raw: dict[str, Any] = json.loads(
        (FIXTURES / "payment_captured.json").read_text(encoding="utf-8")
    )
    raw["payload"]["payment"]["entity"].update(
        order_id=provider_order_id, id=payment_id, amount=amount
    )
    return json.dumps(raw).encode("utf-8")


async def expired_order(
    api: Api, seeder: Seeder, commerce: Commerce, driver: Driver
) -> tuple[Shop, CheckoutResult]:
    shop = await open_shop(seeder, api, "seller", stock=3)
    result = await place_short(commerce, await seeder.user("buyer"), shop)
    await driver.drain()
    await anyio.sleep(SHORT_HOLD_SECONDS + 1)
    await run_job(driver, EXPIRE_SWEEP_JOB)
    await driver.drain()
    return shop, result


async def placed(api: Api, seeder: Seeder, stock: int = 3) -> tuple[Shop, Actor, dict[str, Any]]:
    shop = await open_shop(seeder, api, "seller", stock=stock)
    buyer = await seeder.user("buyer")
    response = await check_out(api, buyer, checkout_body(shop), "k1")
    assert response.status_code == 201, response.text
    return shop, buyer, response.json()


async def placed_order(api: Api, seeder: Seeder, stock: int = 3) -> tuple[Shop, dict[str, Any]]:
    shop, _, body = await placed(api, seeder, stock)
    return shop, body


async def test_an_overdue_order_expires_and_returns_its_units(
    api: Api, seeder: Seeder, app_engine: AsyncEngine, driver: Driver, short_commerce: Commerce
) -> None:
    shop, result = await expired_order(api, seeder, short_commerce, driver)
    assert await order_status(app_engine, result.order.id) == "expired"
    levels = (await api.call("GET", "/v1/seller/stock", token=shop.owner.token)).json()
    assert levels == [{"variant_id": str(shop.variant.id), "on_hand": 3, "held": 0, "available": 3}]


async def test_a_capture_after_expiry_is_refunded_automatically(
    api: Api, seeder: Seeder, app_engine: AsyncEngine, driver: Driver, short_commerce: Commerce
) -> None:
    shop, result = await expired_order(api, seeder, short_commerce, driver)
    provider_order_id = result.payment.provider_order_id
    assert provider_order_id is not None
    payment = fake_of(api).pay(provider_order_id)
    response = await send_webhook(
        api, captured(provider_order_id, payment.id, shop.price), SECRET, "evt_late"
    )
    assert response.status_code == 200
    await driver.drain()
    assert await order_status(app_engine, result.order.id) == "refunded"
    refunds = list(fake_of(api).refunds.values())
    assert len(refunds) == 1
    assert refunds[0].payment_id == payment.id
    assert refunds[0].amount_paise == shop.price
    rows = await count(
        app_engine,
        "SELECT count(*) FROM payments.refunds "
        "WHERE status = 'processed' AND reason = 'late_capture'",
    )
    assert rows == 1


async def test_a_capture_of_the_wrong_amount_is_refunded(
    api: Api, seeder: Seeder, app_engine: AsyncEngine, driver: Driver
) -> None:
    shop, placed = await placed_order(api, seeder)
    provider_order_id = placed["payment"]["provider_order_id"]
    payload = captured(provider_order_id, "pay_Short0000001", shop.price - 1)
    await send_webhook(api, payload, SECRET, "evt_short")
    await driver.drain()
    assert await order_status(app_engine, placed["order"]["id"]) == "refunded"
    assert [r.amount_paise for r in fake_of(api).refunds.values()] == [shop.price - 1]


async def test_a_refund_that_settles_later_completes_on_its_webhook(
    api: Api, seeder: Seeder, app_engine: AsyncEngine, driver: Driver, short_commerce: Commerce
) -> None:
    fake_of(api).refunds_settle_at_once = False
    shop, result = await expired_order(api, seeder, short_commerce, driver)
    provider_order_id = result.payment.provider_order_id
    assert provider_order_id is not None
    late = captured(provider_order_id, "pay_Late00000002", shop.price)
    await send_webhook(api, late, SECRET, "e1")
    await driver.drain()
    assert await order_status(app_engine, result.order.id) == "refund_pending"
    refund = next(iter(fake_of(api).refunds.values()))
    raw = json.loads((FIXTURES / "refund_processed.json").read_text(encoding="utf-8"))
    raw["payload"]["refund"]["entity"].update(
        id=refund.id,
        payment_id=refund.payment_id,
        amount=refund.amount_paise,
        receipt=refund.receipt,
    )
    await send_webhook(api, json.dumps(raw).encode("utf-8"), SECRET, "e2")
    await driver.drain()
    assert await order_status(app_engine, result.order.id) == "refunded"


async def test_the_poll_job_finds_a_capture_without_a_webhook(
    api: Api, seeder: Seeder, app_engine: AsyncEngine, driver: Driver, commerce: Commerce
) -> None:
    _, placed = await placed_order(api, seeder)
    fake_of(api).pay(placed["payment"]["provider_order_id"])
    later = FrozenClock(SystemClock().now() + timedelta(minutes=5))
    poller = Poller(commerce.poller.uow_factory, fake_of(api), commerce.captures, later)
    await poller.poll(Job(UUID(int=1), "payments.poll", {}, 1, 1))
    await driver.drain()
    assert await order_status(app_engine, placed["order"]["id"]) == "paid"


async def test_a_provider_outage_is_retried_by_the_job(
    api: Api, seeder: Seeder, app_engine: AsyncEngine, driver: Driver
) -> None:
    fake_of(api).unavailable = True
    shop = await open_shop(seeder, api, "seller", stock=2)
    buyer = await seeder.user("buyer")
    response = await check_out(api, buyer, checkout_body(shop), "k1")
    assert response.status_code == 201
    assert response.json()["payment"]["provider_order_id"] is None
    fake_of(api).unavailable = False
    await driver.drain()
    polled = await api.call(
        "GET", f"/v1/orders/{response.json()['order']['id']}/payment", token=buyer.token
    )
    assert polled.json()["provider_order_id"].startswith("order_")
    assert polled.json()["status"] == "awaiting_payment"
    assert len(fake_of(api).orders) == 1


async def test_a_lost_answer_is_adopted_by_receipt(
    api: Api, seeder: Seeder, driver: Driver, commerce: Commerce
) -> None:
    shop = await open_shop(seeder, api, "seller", stock=2)
    buyer = await seeder.user("buyer")
    fake = fake_of(api)
    fake.unavailable = True
    response = await check_out(api, buyer, checkout_body(shop), "k1")
    fake.unavailable = False
    await fake.create_order(
        response.json()["order"]["total_paise"], response.json()["payment"]["id"]
    )
    await driver.drain()
    assert len(fake.orders) == 1
    polled = await api.call(
        "GET", f"/v1/orders/{response.json()['order']['id']}/payment", token=buyer.token
    )
    assert polled.json()["provider_order_id"] == next(iter(fake.orders))


async def test_limits_three_live_orders_and_ten_units_per_variant(api: Api, seeder: Seeder) -> None:
    shops = [await open_shop(seeder, api, f"s{i}", stock=50) for i in range(4)]
    buyer = await seeder.user("buyer")
    assert (await check_out(api, buyer, checkout_body(shops[0], 6), "a")).status_code == 201
    over = await check_out(api, buyer, checkout_body(shops[0], 5), "b")
    assert over.status_code == 409
    assert over.json()["error"]["code"] == "limit_reached"
    assert (await check_out(api, buyer, checkout_body(shops[0], 4), "c")).status_code == 201
    assert (await check_out(api, buyer, checkout_body(shops[1]), "d")).status_code == 201
    fourth = await check_out(api, buyer, checkout_body(shops[2]), "e")
    assert fourth.status_code == 409
    assert fourth.json()["error"]["code"] == "limit_reached"
    too_many = await check_out(api, buyer, checkout_body(shops[3], 11), "f")
    assert too_many.status_code == 422


async def test_a_hidden_price_is_404_end_to_end(api: Api, seeder: Seeder) -> None:
    owner = await seeder.user("seller")
    store = await seeder.store(
        owner, StoreStatus.ACTIVE, published=True, prices=PriceVisibility.MEMBERS
    )
    variant = await seeder.variant(await seeder.product(store), 70_000)
    buyer = await seeder.user("buyer")
    body = {
        "store_id": str(store.id),
        "lines": [{"variant_id": str(variant.id), "quantity": 1}],
        "delivery_address": "x",
        "delivery_pin": "560001",
    }
    response = await check_out(api, buyer, body, "k")
    assert response.status_code == 404
    assert "70000" not in response.text


async def test_a_seller_cannot_buy_from_their_own_store(api: Api, seeder: Seeder) -> None:
    shop = await open_shop(seeder, api, "seller", stock=2)
    response = await check_out(api, shop.owner, checkout_body(shop), "k")
    assert response.status_code == 404


async def test_the_seller_ships_and_delivers_a_paid_order(
    api: Api, seeder: Seeder, app_engine: AsyncEngine, driver: Driver
) -> None:
    shop, placed = await placed_order(api, seeder)
    order_id = placed["order"]["id"]
    early = await api.call("POST", f"/v1/seller/orders/{order_id}/ship", token=shop.owner.token)
    assert early.status_code == 409
    provider_order_id = placed["payment"]["provider_order_id"]
    await send_webhook(api, captured(provider_order_id, "pay_Ship000001", shop.price), SECRET, "e")
    await driver.drain()
    for step, status in (("ship", "shipped"), ("deliver", "delivered")):
        moved = await api.call(
            "POST", f"/v1/seller/orders/{order_id}/{step}", token=shop.owner.token
        )
        assert moved.status_code == 200, moved.text
        assert moved.json()["status"] == status
    listing = (await api.call("GET", "/v1/seller/orders?limit=1", token=shop.owner.token)).json()
    assert [item["id"] for item in listing["items"]] == [order_id]


async def test_a_buyer_cancels_and_the_units_come_back(
    api: Api, seeder: Seeder, app_engine: AsyncEngine, driver: Driver
) -> None:
    shop, buyer, body = await placed(api, seeder)
    order_id = body["order"]["id"]
    stranger = await api.call("POST", f"/v1/orders/{order_id}/cancel", token=shop.owner.token)
    assert stranger.status_code == 404
    cancelled = await api.call("POST", f"/v1/orders/{order_id}/cancel", token=buyer.token)
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "cancelled"
    again = await api.call("POST", f"/v1/orders/{order_id}/cancel", token=buyer.token)
    assert again.status_code == 409
    await driver.drain()
    levels = (await api.call("GET", "/v1/seller/stock", token=shop.owner.token)).json()
    assert levels[0]["held"] == 0
    assert levels[0]["available"] == 3
    mine = (await api.call("GET", "/v1/orders", token=buyer.token)).json()
    assert [item["status"] for item in mine["items"]] == ["cancelled"]
    assert mine["next"] is None


async def test_a_job_carrying_another_tenants_context_changes_nothing(
    api: Api, seeder: Seeder, app_engine: AsyncEngine, driver: Driver, short_commerce: Commerce
) -> None:
    shop = await open_shop(seeder, api, "seller", stock=3)
    buyer = await seeder.user("buyer")
    result = await place_short(short_commerce, buyer, shop)
    await anyio.sleep(SHORT_HOLD_SECONDS + 1)
    stranger = await seeder.user("stranger")
    other_owner = await seeder.user("other")
    other_store = await seeder.store(other_owner, StoreStatus.ACTIVE, published=True)
    strangers = (
        (ActorRole.BUYER, stranger.user_id, None),
        (ActorRole.SELLER, other_owner.user_id, other_store.id),
    )
    for role, user, store in strangers:
        payload: dict[str, str | None] = {
            "order_id": str(result.order.id),
            "role": role.value,
            "user_id": str(user),
            "store_id": None if store is None else str(store),
        }
        await run_job(driver, EXPIRE_ORDER_JOB, payload)
    assert await order_status(app_engine, result.order.id) == OrderStatus.PENDING_PAYMENT.value
    own = {"order_id": str(result.order.id), "role": "buyer", "user_id": str(buyer.user_id)}
    await run_job(driver, EXPIRE_ORDER_JOB, own | {"store_id": None})
    assert await order_status(app_engine, result.order.id) == OrderStatus.EXPIRED.value
