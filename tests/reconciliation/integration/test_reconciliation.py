from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from haatly.ledger.public import Ledger, LedgerGateway, TransferSpec, derive_id
from haatly.payments.domain.money import AccountCode, platform_account, seller_payable
from haatly.platform.public import IDEMPOTENCY_HEADER, SystemClock, Uuid7Source
from haatly.reconciliation.public import MismatchKind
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
    run_job,
)
from tests.world import Api, Seeder

pytestmark = pytest.mark.anyio

STORES = 4
ORDERS_PER_STORE = 5
PRICE = 40_000
IDS = Uuid7Source(SystemClock())


async def capture(api: Api, commerce: Commerce, placed: dict[str, Any]) -> None:
    attempt = fake_of(api).pay(placed["payment"]["provider_order_id"])
    await commerce.captures.record(attempt.order_id, attempt.id, attempt.amount_paise)


async def seller(api: Api, shop: Shop, path: str, **kwargs: Any) -> Any:
    response = await api.call("POST", path, token=shop.owner.token, **kwargs)
    assert response.is_success, response.text
    return response


async def sold_and_delivered(
    api: Api, seeder: Seeder, commerce: Commerce, store: int
) -> tuple[Shop, list[str]]:
    shop = await open_shop(seeder, api, f"seller{store}", stock=ORDERS_PER_STORE, price=PRICE)
    buyer = await seeder.user(f"buyer{store}")
    order_ids = []
    for number in range(ORDERS_PER_STORE):
        placed = (await check_out(api, buyer, checkout_body(shop), f"k{number}")).json()
        await capture(api, commerce, placed)
        order_id = placed["order"]["id"]
        order_ids.append(order_id)
        if number % 2 == 0:
            await seller(
                api,
                shop,
                f"/v1/seller/orders/{order_id}/refunds",
                json={"amount_paise": 1_001 * (number + 1), "reason": "goodwill"},
                headers={IDEMPOTENCY_HEADER: f"r{number}"},
            )
        for step in ("ship", "deliver"):
            await seller(api, shop, f"/v1/seller/orders/{order_id}/{step}")
    return shop, order_ids


async def close_return_windows(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.execute(text(SYSTEM_SQL))
        await connection.execute(
            text("UPDATE ordering.orders SET delivered_at = :t WHERE status = 'delivered'"),
            {"t": SystemClock().now() - timedelta(days=8)},
        )


async def test_simulated_orders_with_refunds_and_payouts_reconcile_to_zero(
    api: Api, seeder: Seeder, driver: Driver, commerce: Commerce, app_engine: AsyncEngine
) -> None:
    shops = [await sold_and_delivered(api, seeder, commerce, store) for store in range(STORES)]
    await driver.drain()
    await close_return_windows(app_engine)
    await run_job(driver, "ordering.complete_sweep")
    await driver.drain()
    await run_job(driver, "payouts.sweep")
    await driver.drain()
    paid = await count(app_engine, "SELECT count(*) FROM payouts.payouts WHERE status = 'paid'")
    assert paid == STORES
    items = await count(app_engine, "SELECT count(*) FROM payouts.payout_items")
    assert items == STORES * ORDERS_PER_STORE
    for shop, _ in shops:
        found = await api.app.state.ledger.lookup_balances([seller_payable(shop.store.id).id])
        assert found[0].credits_posted - found[0].debits_posted == 0
    report = await commerce.reconciliation.reconcile()
    assert report.checked_payments == STORES * ORDERS_PER_STORE
    assert report.checked_stores == STORES
    assert report.mismatches == ()
    assert report.unexplained_paise == 0
    await run_job(driver, "payouts.sweep")
    await driver.drain()
    again = await count(app_engine, "SELECT count(*) FROM payouts.payouts")
    assert again == STORES


async def test_a_stuck_refund_is_settled_by_reconciliation(
    api: Api, seeder: Seeder, driver: Driver, commerce: Commerce, app_engine: AsyncEngine
) -> None:
    fake = fake_of(api)
    fake.refunds_settle_at_once = False
    shop = await open_shop(seeder, api, "seller", stock=1, price=PRICE)
    buyer = await seeder.user("buyer")
    placed = (await check_out(api, buyer, checkout_body(shop), "k")).json()
    await capture(api, commerce, placed)
    await seller(
        api,
        shop,
        f"/v1/seller/orders/{placed['order']['id']}/refunds",
        json={"amount_paise": 5_000, "reason": "late"},
        headers={IDEMPOTENCY_HEADER: "r"},
    )
    await driver.drain()
    provider_refund = next(iter(fake.refunds.values()))
    fake.refunds[provider_refund.id] = replace(provider_refund, status="processed")
    async with app_engine.begin() as connection:
        await connection.execute(text(SYSTEM_SQL))
        await connection.execute(
            text("UPDATE payments.refunds SET updated_at = :t"),
            {"t": SystemClock().now() - timedelta(hours=2)},
        )
    report = await commerce.reconciliation.reconcile()
    assert report.settled_refunds == 1
    processed = await count(
        app_engine, "SELECT count(*) FROM payments.refunds WHERE status = 'processed'"
    )
    assert processed == 1
    assert report.mismatches == ()


async def test_each_planted_mismatch_is_detected_and_shown_to_admins(
    api: Api, seeder: Seeder, driver: Driver, commerce: Commerce
) -> None:
    fake = fake_of(api)
    shop = await open_shop(seeder, api, "seller", stock=2, price=PRICE)
    buyer = await seeder.user("buyer")
    placed = (await check_out(api, buyer, checkout_body(shop), "k")).json()
    await capture(api, commerce, placed)
    ours = next(iter(fake.payments.values()))
    fake.payments[ours.id] = replace(ours, amount_paise=ours.amount_paise + 100)
    stranger = fake.pay(fake.orders[placed["payment"]["provider_order_id"]].id)
    fake.payments[stranger.id] = replace(stranger, order_id="order_Unknown0001")
    gateway: LedgerGateway = api.app.state.ledger
    planted = IDS.new_id()
    bogus = TransferSpec(
        derive_id(planted, "planted"),
        platform_account(AccountCode.GATEWAY_RECEIVABLE).id,
        seller_payable(shop.store.id).id,
        777,
        Ledger.INR,
        49,
    )
    assert await gateway.create_transfers(planted, [bogus]) == ["created"]
    report = await commerce.reconciliation.reconcile()
    kinds = {mismatch.kind for mismatch in report.mismatches}
    assert kinds == {
        MismatchKind.AMOUNT_MISMATCH,
        MismatchKind.MISSING_CAPTURE,
        MismatchKind.LEDGER_MISMATCH,
    }
    assert report.unexplained_paise == 100 + stranger.amount_paise + 777
    admin = await seeder.user("admin", admin=True)
    listed = await api.call("GET", "/v1/admin/reconciliation/exceptions", token=admin.token)
    assert {item["kind"] for item in listed.json()} == {kind.value for kind in kinds}
    refused = await api.call("GET", "/v1/admin/reconciliation/exceptions", token=shop.owner.token)
    assert refused.status_code == 403
    fake.payments.clear()
    fake.payments[ours.id] = ours
    await gateway.create_transfers(
        IDS.new_id(),
        [
            TransferSpec(
                derive_id(IDS.new_id(), "undo"),
                seller_payable(shop.store.id).id,
                platform_account(AccountCode.GATEWAY_RECEIVABLE).id,
                777,
                Ledger.INR,
                49,
            )
        ],
    )
    healed = await commerce.reconciliation.reconcile()
    assert healed.mismatches == ()
    remaining = await api.call("GET", "/v1/admin/reconciliation/exceptions", token=admin.token)
    assert remaining.json() == []
