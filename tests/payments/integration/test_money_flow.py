import json
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from haatly.ledger.public import LedgerGateway
from haatly.ordering.public import NotAllowedToBuyError, Placer
from haatly.payments.domain.money import AccountCode, platform_account, seller_payable
from haatly.payments.public import RefundAsk
from haatly.platform.public import IDEMPOTENCY_HEADER, ActorRole, SystemClock, TenantContext
from haatly.services import Commerce
from tests.payments.conftest import (
    SYSTEM_SQL,
    Driver,
    Shop,
    check_out,
    checkout_body,
    count,
    fake_of,
    open_shop,
    order_status,
    run_job,
    send_webhook,
)
from tests.world import Actor, Api, Seeder

pytestmark = pytest.mark.anyio

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
SECRET = "whsec_test_0123456789"
PRICE = 100_000
FEE_BPS = 250


async def balance(api: Api, account: int) -> int:
    gateway: LedgerGateway = api.app.state.ledger
    found = await gateway.lookup_balances([account])
    return 0 if not found else found[0].credits_posted - found[0].debits_posted


async def revenue(api: Api) -> int:
    return await balance(api, platform_account(AccountCode.PLATFORM_REVENUE).id)


async def paid_order(
    api: Api, seeder: Seeder, driver: Driver, quantity: int = 1
) -> tuple[Shop, Actor, dict[str, Any]]:
    shop = await open_shop(seeder, api, "seller", stock=5, price=PRICE)
    admin = await seeder.user("admin", admin=True)
    fee_path = f"/v1/admin/stores/{shop.store.id}/platform-fee"
    await api.call("PUT", fee_path, token=admin.token, json={"platform_fee_bps": FEE_BPS})
    buyer = await seeder.user("buyer")
    placed: dict[str, Any] = (
        await check_out(api, buyer, checkout_body(shop, quantity), "k")
    ).json()
    provider_order_id = placed["payment"]["provider_order_id"]
    attempt = fake_of(api).pay(provider_order_id)
    raw = json.loads((FIXTURES / "payment_captured.json").read_text(encoding="utf-8"))
    raw["payload"]["payment"]["entity"].update(
        order_id=provider_order_id, id=attempt.id, amount=attempt.amount_paise
    )
    await send_webhook(api, json.dumps(raw).encode("utf-8"), SECRET, f"cap-{attempt.id}")
    await driver.drain()
    return shop, buyer, placed


async def refund(api: Api, shop: Shop, order_id: str, amount: int, key: str) -> Any:
    return await api.call(
        "POST",
        f"/v1/seller/orders/{order_id}/refunds",
        token=shop.owner.token,
        json={"amount_paise": amount, "reason": "goodwill"},
        headers={IDEMPOTENCY_HEADER: key},
    )


async def test_a_capture_posts_seller_and_fee_legs(
    api: Api, seeder: Seeder, driver: Driver
) -> None:
    before = await revenue(api)
    shop, _, placed = await paid_order(api, seeder, driver)
    fee = PRICE * FEE_BPS // 10_000
    assert await balance(api, seller_payable(shop.store.id).id) == PRICE - fee
    assert await revenue(api) - before == fee
    assert await order_status(driver.engine, placed["order"]["id"]) == "paid"


async def test_partial_refunds_end_to_end_reverse_in_proportion(
    api: Api, seeder: Seeder, driver: Driver, app_engine: AsyncEngine
) -> None:
    fake_of(api).refunds_settle_at_once = False
    before = await revenue(api)
    shop, _, placed = await paid_order(api, seeder, driver)
    order_id = placed["order"]["id"]
    fee = PRICE * FEE_BPS // 10_000
    first = await refund(api, shop, order_id, 30_001, "r1")
    assert first.status_code == 202, first.text
    again = await refund(api, shop, order_id, 30_001, "r1")
    assert again.json() == first.json()
    await driver.drain()
    assert len(fake_of(api).refunds) == 1
    provider_refund = next(iter(fake_of(api).refunds.values()))
    raw = json.loads((FIXTURES / "refund_processed.json").read_text(encoding="utf-8"))
    raw["payload"]["refund"]["entity"].update(
        id=provider_refund.id,
        payment_id=provider_refund.payment_id,
        amount=provider_refund.amount_paise,
        receipt=provider_refund.receipt,
    )
    await send_webhook(api, json.dumps(raw).encode("utf-8"), SECRET, "rf1")
    await driver.drain()
    part = 30_001 * fee // PRICE
    payable = seller_payable(shop.store.id).id
    assert await balance(api, payable) == (PRICE - fee) - (30_001 - part)
    assert await revenue(api) - before == fee - part
    assert await order_status(app_engine, order_id) == "paid"
    fake_of(api).refunds_settle_at_once = True
    rest = await refund(api, shop, order_id, PRICE - 30_001, "r2")
    assert rest.status_code == 202
    await driver.drain()
    assert await order_status(app_engine, order_id) == "refunded"
    assert await balance(api, payable) == 0
    assert await revenue(api) - before == 0
    too_much = await refund(api, shop, order_id, 1, "r3")
    assert too_much.status_code == 409


async def test_a_full_refund_after_shipping_must_be_a_return(
    api: Api, seeder: Seeder, driver: Driver
) -> None:
    shop, _, placed = await paid_order(api, seeder, driver)
    order_id = placed["order"]["id"]
    await api.call("POST", f"/v1/seller/orders/{order_id}/ship", token=shop.owner.token)
    full = await refund(api, shop, order_id, PRICE, "full")
    assert full.status_code == 409
    other = await seeder.user("other")
    await seeder.store(other, shop.store.status, published=True)
    foreign = await api.call(
        "POST",
        f"/v1/seller/orders/{order_id}/refunds",
        token=other.token,
        json={"amount_paise": 1, "reason": "x"},
        headers={IDEMPOTENCY_HEADER: "f"},
    )
    assert foreign.status_code == 404


async def deliver(api: Api, shop: Shop, order_id: str) -> None:
    for step in ("ship", "deliver"):
        moved = await api.call(
            "POST", f"/v1/seller/orders/{order_id}/{step}", token=shop.owner.token
        )
        assert moved.status_code == 200, moved.text


async def test_a_received_return_restocks_and_refunds_everything(
    api: Api, seeder: Seeder, driver: Driver, app_engine: AsyncEngine
) -> None:
    shop, buyer, placed = await paid_order(api, seeder, driver, quantity=2)
    order_id = placed["order"]["id"]
    await deliver(api, shop, order_id)
    asked = await api.call(
        "POST", f"/v1/orders/{order_id}/returns", token=buyer.token, json={"reason": "too big"}
    )
    assert asked.status_code == 201, asked.text
    return_id = asked.json()["id"]
    early = await api.call(
        "POST", f"/v1/seller/returns/{return_id}/receive", token=shop.owner.token
    )
    assert early.status_code == 409
    for action, expected in (("approve", "approved"), ("receive", "received")):
        moved = await api.call(
            "POST", f"/v1/seller/returns/{return_id}/{action}", token=shop.owner.token
        )
        assert moved.json()["status"] == expected, moved.text
    await driver.drain()
    assert await order_status(app_engine, order_id) == "refunded"
    returned = await count(
        app_engine,
        "SELECT count(*) FROM payments.returns WHERE id = :r AND status = 'refunded'",
        r=return_id,
    )
    assert returned == 1
    levels = (await api.call("GET", "/v1/seller/stock", token=shop.owner.token)).json()
    assert levels[0]["on_hand"] == 5
    assert await balance(api, seller_payable(shop.store.id).id) == 0


async def test_a_rejected_return_completes_the_order(
    api: Api, seeder: Seeder, driver: Driver, app_engine: AsyncEngine
) -> None:
    shop, buyer, placed = await paid_order(api, seeder, driver)
    order_id = placed["order"]["id"]
    not_yet = await api.call(
        "POST", f"/v1/orders/{order_id}/returns", token=buyer.token, json={"reason": "x"}
    )
    assert not_yet.status_code == 409
    await deliver(api, shop, order_id)
    asked = await api.call(
        "POST", f"/v1/orders/{order_id}/returns", token=buyer.token, json={"reason": "x"}
    )
    rejected = await api.call(
        "POST", f"/v1/seller/returns/{asked.json()['id']}/reject", token=shop.owner.token
    )
    assert rejected.json()["status"] == "rejected"
    assert await order_status(app_engine, order_id) == "completed"


async def test_delivered_orders_complete_after_the_return_window(
    api: Api, seeder: Seeder, driver: Driver, app_engine: AsyncEngine
) -> None:
    shop, buyer, placed = await paid_order(api, seeder, driver)
    order_id = placed["order"]["id"]
    await deliver(api, shop, order_id)
    await run_job(driver, "ordering.complete_sweep")
    await driver.drain()
    assert await order_status(app_engine, order_id) == "delivered"
    async with app_engine.begin() as connection:
        await connection.execute(text(SYSTEM_SQL))
        await connection.execute(
            text("UPDATE ordering.orders SET delivered_at = :t WHERE id = :o"),
            {"t": SystemClock().now() - timedelta(days=8), "o": order_id},
        )
    late = await api.call(
        "POST", f"/v1/orders/{order_id}/returns", token=buyer.token, json={"reason": "x"}
    )
    assert late.status_code == 409
    await run_job(driver, "ordering.complete_sweep")
    await driver.drain()
    assert await order_status(app_engine, order_id) == "completed"


async def test_a_settlement_posts_bank_and_fee_legs_once(
    api: Api, driver: Driver, commerce: Commerce
) -> None:
    bank = platform_account(AccountCode.BANK).id
    expense = platform_account(AccountCode.GATEWAY_FEE_EXPENSE).id
    bank_before, expense_before = await balance(api, bank), await balance(api, expense)
    payload = {"provider_settlement_id": "setl_Test0001", "net_paise": "9800", "fee_paise": "200"}
    for _ in range(2):
        await run_job(driver, "payments.record_settlement", payload)
    assert await balance(api, bank) - bank_before == -9_800
    assert await balance(api, expense) - expense_before == -200
    first = await commerce.settlements.record("setl_Test0001", 9_800, 200)
    second = await commerce.settlements.record("setl_Test0001", 9_800, 200)
    assert first == second


async def test_refund_and_return_edges(
    api: Api, seeder: Seeder, driver: Driver, commerce: Commerce
) -> None:
    shop, buyer, placed = await paid_order(api, seeder, driver)
    order_id = placed["order"]["id"]
    too_much = await refund(api, shop, order_id, PRICE + 1, "big")
    assert too_much.status_code == 409
    unknown = await api.call(
        "POST", f"/v1/orders/{uuid4()}/returns", token=buyer.token, json={"reason": "x"}
    )
    assert unknown.status_code == 404
    no_return = await api.call(
        "POST", f"/v1/seller/returns/{uuid4()}/approve", token=shop.owner.token
    )
    assert no_return.status_code == 404
    assert buyer.user_id is not None
    as_buyer = TenantContext(ActorRole.BUYER, buyer.user_id)
    with pytest.raises(NotAllowedToBuyError):
        await commerce.seller_refunds.request(as_buyer, UUID(order_id), 1, "x", "k")
    whole = await refund(api, shop, order_id, PRICE, "whole")
    assert whole.status_code == 202
    await driver.drain()
    assert await order_status(driver.engine, order_id) == "refunded"
    placer = Placer(ActorRole.BUYER, buyer.user_id, None)
    nothing_left = RefundAsk(UUID(order_id), "again", "seller:late", 10)
    assert await commerce.refunds.requested(placer, nothing_left) is None
