import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from haatly.payments.public import hex_hmac
from tests.payments.conftest import (
    Driver,
    check_out,
    checkout_body,
    count,
    fake_of,
    open_shop,
    order_status,
    send_webhook,
)
from tests.world import Api, Seeder

pytestmark = pytest.mark.anyio

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
SECRET = "whsec_test_0123456789"
PARALLEL_BUYERS = 50
REPLAYS = 20
LIVE_OR_PAID = (
    "SELECT count(*) FROM ordering.orders AS o "
    "JOIN ledger.intents AS i ON i.reference_id = o.hold_id AND i.kind = 'inventory.hold' "
    "WHERE o.store_id = :store AND ((o.status = 'pending_payment' AND i.status = 'applied') "
    "OR o.status = 'paid')"
)


def captured_payload(provider_order_id: str, payment_id: str, amount: int) -> bytes:
    raw: dict[str, Any] = json.loads(
        (FIXTURES / "payment_captured.json").read_text(encoding="utf-8")
    )
    entity = raw["payload"]["payment"]["entity"]
    entity.update(order_id=provider_order_id, id=payment_id, amount=amount)
    return json.dumps(raw).encode("utf-8")


async def test_fifty_parallel_buyers_on_one_unit_make_exactly_one_order(
    api: Api, seeder: Seeder, app_engine: AsyncEngine
) -> None:
    shop = await open_shop(seeder, api, "seller", stock=1)
    buyers = [await seeder.user(f"buyer{i}") for i in range(PARALLEL_BUYERS)]
    responses = await asyncio.gather(
        *(check_out(api, buyer, checkout_body(shop), f"k-{i}") for i, buyer in enumerate(buyers))
    )
    statuses = sorted(response.status_code for response in responses)
    assert statuses.count(201) == 1, statuses
    assert statuses.count(409) == PARALLEL_BUYERS - 1, statuses
    losers = [r.json()["error"]["code"] for r in responses if r.status_code == 409]
    assert set(losers) == {"out_of_stock"}
    assert await count(app_engine, LIVE_OR_PAID, store=str(shop.store.id)) == 1
    cancelled = await count(
        app_engine,
        "SELECT count(*) FROM ordering.orders WHERE store_id = :store "
        "AND status = 'cancelled' AND cancel_reason = 'out_of_stock'",
        store=str(shop.store.id),
    )
    assert cancelled == PARALLEL_BUYERS - 1


async def test_a_placed_order_has_a_provider_order_at_once(api: Api, seeder: Seeder) -> None:
    shop = await open_shop(seeder, api, "seller", stock=5)
    buyer = await seeder.user("buyer")
    response = await check_out(api, buyer, checkout_body(shop, 2), "k1")
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["order"]["total_paise"] == 2 * shop.price
    assert body["payment"]["status"] == "awaiting_payment"
    assert body["payment"]["provider_order_id"].startswith("order_")
    assert body["payment"]["key_id"] == "rzp_test_fake"
    provider_order = fake_of(api).orders[body["payment"]["provider_order_id"]]
    assert provider_order.receipt == body["payment"]["id"]
    assert provider_order.amount_paise == 2 * shop.price


async def test_the_same_key_replays_and_a_new_body_is_refused(api: Api, seeder: Seeder) -> None:
    shop = await open_shop(seeder, api, "seller", stock=5)
    buyer = await seeder.user("buyer")
    first = await check_out(api, buyer, checkout_body(shop), "same")
    again = await check_out(api, buyer, checkout_body(shop), "same")
    other = await check_out(api, buyer, checkout_body(shop, 2), "same")
    assert first.status_code == again.status_code == 201
    assert again.json() == first.json()
    assert again.headers["Idempotent-Replayed"] == "true"
    assert other.status_code == 422
    assert len(fake_of(api).orders) == 1


async def test_twenty_replays_of_a_capture_change_the_order_once(
    api: Api, seeder: Seeder, app_engine: AsyncEngine, driver: Driver
) -> None:
    shop = await open_shop(seeder, api, "seller", stock=3)
    buyer = await seeder.user("buyer")
    placed = (await check_out(api, buyer, checkout_body(shop), "k1")).json()
    provider_order_id = placed["payment"]["provider_order_id"]
    payload = captured_payload(provider_order_id, "pay_Replay000001", shop.price)
    for attempt in range(REPLAYS):
        event_id = "evt_same" if attempt % 2 == 0 else f"evt_{attempt}"
        response = await send_webhook(api, payload, SECRET, event_id)
        assert response.status_code == 200
        await driver.drain()
    order_id = placed["order"]["id"]
    assert await order_status(app_engine, order_id) == "paid"
    changes = await count(
        app_engine,
        "SELECT count(*) FROM ordering.order_events WHERE order_id = :o AND to_status = 'paid'",
        o=order_id,
    )
    assert changes == 1
    inbox = await count(app_engine, "SELECT count(*) FROM payments.webhook_inbox")
    assert inbox == REPLAYS // 2 + 1
    captures = await count(
        app_engine,
        "SELECT count(*) FROM inventory.movements WHERE kind = 'capture' AND store_id = :s",
        s=str(shop.store.id),
    )
    assert captures == 1


@pytest.mark.parametrize(
    "signature", [None, "", "deadbeef", "0" * 64, "signed-with-another-secret"]
)
async def test_a_bad_signature_is_401_and_writes_nothing(
    api: Api, app_engine: AsyncEngine, signature: str | None
) -> None:
    body = (FIXTURES / "payment_captured.json").read_bytes()
    headers = {"Content-Type": "application/json", "x-razorpay-event-id": "evt_bad"}
    if signature == "signed-with-another-secret":
        headers["X-Razorpay-Signature"] = hex_hmac("another-secret", body)
    elif signature is not None:
        headers["X-Razorpay-Signature"] = signature
    response = await api.client.post("/v1/webhooks/razorpay", content=body, headers=headers)
    assert response.status_code == 401
    assert await count(app_engine, "SELECT count(*) FROM payments.webhook_inbox") == 0
    assert await count(app_engine, "SELECT count(*) FROM platform.jobs") == 0


async def test_a_signed_body_that_is_not_json_is_400_and_writes_nothing(
    api: Api, app_engine: AsyncEngine
) -> None:
    response = await send_webhook(api, b"[1, 2", SECRET, "evt_x")
    assert response.status_code == 400
    assert await count(app_engine, "SELECT count(*) FROM payments.webhook_inbox") == 0


async def test_a_malformed_known_event_is_dead_lettered(
    api: Api, app_engine: AsyncEngine, driver: Driver
) -> None:
    raw = json.loads((FIXTURES / "payment_captured.json").read_text(encoding="utf-8"))
    raw["payload"]["payment"]["entity"]["amount"] = "a lot"
    response = await send_webhook(api, json.dumps(raw).encode("utf-8"), SECRET, "evt_bad_amount")
    assert response.status_code == 200
    await driver.drain()
    dead = await count(
        app_engine, "SELECT count(*) FROM payments.webhook_inbox WHERE status = 'dead_lettered'"
    )
    assert dead == 1


async def test_an_unknown_event_is_ignored(
    api: Api, app_engine: AsyncEngine, driver: Driver
) -> None:
    payload = (FIXTURES / "payment_authorized.json").read_bytes()
    assert (await send_webhook(api, payload, SECRET, "evt_auth")).status_code == 200
    await driver.drain()
    ignored = await count(
        app_engine, "SELECT count(*) FROM payments.webhook_inbox WHERE status = 'ignored'"
    )
    assert ignored == 1
