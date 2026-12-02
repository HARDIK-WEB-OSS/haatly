import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from haatly.ledger.public import IntentStatus, LedgerUnavailableError
from haatly.payments.public import RazorpayHttp, razorpay_client
from haatly.payouts.public import (
    NotASellerError,
    PayoutRefusedError,
    PayoutStatus,
    RazorpayRoute,
    SimulatedPayouts,
)
from haatly.platform.public import ActorRole, Job, SystemClock, TenantContext, Uuid7Source
from haatly.reconciliation.app.reconciliation import held_balance
from haatly.services import Commerce, prune_handler
from tests.payments.conftest import SYSTEM_SQL, Driver, check_out, checkout_body, count, fake_of
from tests.payments.conftest import open_shop as shop_with
from tests.world import Api, Seeder

pytestmark = pytest.mark.anyio

IDS = Uuid7Source(SystemClock())
ACCOUNT = "acc_Linked0001"


def route(handler: Any, account: str = ACCOUNT) -> RazorpayRoute:
    client = httpx.AsyncClient(
        base_url="https://api.razorpay.test", transport=httpx.MockTransport(handler)
    )
    return RazorpayRoute(client, lambda _: account)


@pytest.mark.parametrize(
    ("answer", "expected"),
    [("processed", "paid"), ("pending", "pending"), ("reversed", "failed")],
)
async def test_route_transfers_send_the_linked_account_and_map_the_status(
    answer: str, expected: str
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"id": "trf_Test0001", "status": answer})

    payout = IDS.new_id()
    result = await route(handler).submit(payout, IDS.new_id(), 1_234)
    assert (result.id, result.status) == ("trf_Test0001", expected)
    body = json.loads(seen[0].content)
    assert body == {
        "account": ACCOUNT,
        "amount": 1_234,
        "currency": "INR",
        "notes": {"payout_id": str(payout)},
    }
    assert seen[0].url.path == "/v1/transfers"


async def test_route_refuses_errors_outages_and_bad_accounts() -> None:
    def refused(_: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"code": "BAD_REQUEST_ERROR"}})

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    for gateway in (route(refused), route(down), route(refused, account="not-an-account")):
        with pytest.raises(PayoutRefusedError):
            await gateway.submit(IDS.new_id(), IDS.new_id(), 1)


def payment(payment_id: str, status: str) -> dict[str, Any]:
    return {"id": payment_id, "order_id": "order_X", "amount": 1, "status": status}


async def test_razorpay_lists_payments_page_by_page() -> None:
    pages = [
        {
            "items": [
                {"id": f"pay_P{i:03d}", "order_id": "order_X", "amount": 1, "status": "captured"}
                for i in range(100)
            ]
        },
        {"items": [{"id": "pay_Last", "order_id": "order_X", "amount": 1, "status": "failed"}]},
    ]
    skips: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        skips.append(request.url.params["skip"])
        return httpx.Response(200, json=pages[len(skips) - 1])

    client = razorpay_client(
        "https://api.razorpay.test", "k", "s", 5.0, httpx.MockTransport(handler)
    )
    start = datetime(2026, 11, 1, tzinfo=UTC)
    found = await RazorpayHttp(client, "k").payments_between(start, start + timedelta(days=1))
    assert len(found) == 101
    assert skips == ["0", "100"]


async def completed_order(api: Api, seeder: Seeder, commerce: Commerce, driver: Driver) -> Any:
    shop = await shop_with(seeder, api, "seller", stock=1, price=10_000)
    buyer = await seeder.user("buyer")
    placed = (await check_out(api, buyer, checkout_body(shop), "k")).json()
    attempt = fake_of(api).pay(placed["payment"]["provider_order_id"])
    await commerce.captures.record(attempt.order_id, attempt.id, attempt.amount_paise)
    for step in ("ship", "deliver"):
        await api.call(
            "POST", f"/v1/seller/orders/{placed['order']['id']}/{step}", token=shop.owner.token
        )
    async with driver.engine.begin() as connection:
        await connection.execute(text(SYSTEM_SQL))
        await connection.execute(
            text("UPDATE ordering.orders SET delivered_at = :t"),
            {"t": SystemClock().now() - timedelta(days=8)},
        )
    await driver.runner.handlers["ordering.complete_sweep"](Job(UUID(int=1), "x", {}, 1, 1))
    await driver.drain()
    return shop


async def test_a_failed_payout_returns_the_money_to_the_seller(
    api: Api, seeder: Seeder, commerce: Commerce, driver: Driver, app_engine: AsyncEngine
) -> None:
    shop = await completed_order(api, seeder, commerce, driver)
    assert shop.owner.user_id is not None
    context = TenantContext(ActorRole.SELLER, shop.owner.user_id, shop.store.id)
    payouts = replace(commerce.payouts, gateway=SimulatedPayouts(fail_next=True))
    payout = await payouts.pay(context, shop.store.id)
    assert payout is not None
    assert payout.status is PayoutStatus.FAILED
    failed = await count(app_engine, "SELECT count(*) FROM payouts.payouts WHERE status = 'failed'")
    assert failed == 1
    retried = await commerce.payouts.pay(context, shop.store.id)
    assert retried is not None
    assert retried.status is PayoutStatus.PAID
    assert await commerce.payouts.pay(context, shop.store.id) is None


async def test_a_payout_the_ledger_refuses_is_marked_failed(
    api: Api, seeder: Seeder, commerce: Commerce, driver: Driver
) -> None:
    shop = await completed_order(api, seeder, commerce, driver)
    assert shop.owner.user_id is not None
    context = TenantContext(ActorRole.SELLER, shop.owner.user_id, shop.store.id)

    class Refusing:
        async def apply(self, intent_id: UUID, context: TenantContext) -> Any:
            return IntentStatus.REJECTED

    payouts = replace(commerce.payouts, applier=Refusing())
    payout = await payouts.pay(context, shop.store.id)
    assert payout is not None
    assert payout.status is PayoutStatus.FAILED


async def test_a_pending_route_payout_waits_as_submitted(
    api: Api, seeder: Seeder, commerce: Commerce, driver: Driver
) -> None:
    shop = await completed_order(api, seeder, commerce, driver)
    assert shop.owner.user_id is not None
    context = TenantContext(ActorRole.SELLER, shop.owner.user_id, shop.store.id)

    def pending(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"id": "trf_Wait0001", "status": "pending"})

    payouts = replace(commerce.payouts, gateway=route(pending))
    payout = await payouts.pay(context, shop.store.id)
    assert payout is not None
    assert payout.status is PayoutStatus.SUBMITTED


async def test_a_fully_refunded_order_makes_an_empty_payout(
    api: Api, seeder: Seeder, commerce: Commerce, driver: Driver, app_engine: AsyncEngine
) -> None:
    shop = await completed_order(api, seeder, commerce, driver)
    assert shop.owner.user_id is not None
    async with app_engine.begin() as connection:
        await connection.execute(text(SYSTEM_SQL))
        await connection.execute(text("UPDATE payments.payments SET fee_paise = captured_paise"))
    context = TenantContext(ActorRole.SELLER, shop.owner.user_id, shop.store.id)
    payout = await commerce.payouts.pay(context, shop.store.id)
    assert payout is not None
    assert payout.status is PayoutStatus.EMPTY


async def test_a_ledger_outage_does_not_stop_a_payout(
    api: Api, seeder: Seeder, commerce: Commerce, driver: Driver
) -> None:
    shop = await completed_order(api, seeder, commerce, driver)
    assert shop.owner.user_id is not None
    context = TenantContext(ActorRole.SELLER, shop.owner.user_id, shop.store.id)

    class Down:
        async def apply(self, intent_id: UUID, context: TenantContext) -> IntentStatus:
            raise LedgerUnavailableError

    payout = await replace(commerce.payouts, applier=Down()).pay(context, shop.store.id)
    assert payout is not None
    assert payout.status is PayoutStatus.PAID


async def test_reconciliation_runs_as_a_job_and_reads_a_missing_balance_as_zero(
    commerce: Commerce,
) -> None:
    await commerce.reconciliation.run(Job(UUID(int=1), "reconciliation.daily", {}, 1, 1))
    assert held_balance(None) == 0


async def test_pruning_removes_only_what_is_past_retention(
    api: Api, seeder: Seeder, commerce: Commerce, app_engine: AsyncEngine
) -> None:
    old = SystemClock().now() - timedelta(days=30)
    user = await seeder.user("sleepy")
    async with app_engine.begin() as connection:
        await connection.execute(text(SYSTEM_SQL))
        await connection.execute(
            text(
                "UPDATE identity.sessions SET created_at = :t, last_seen_at = :t WHERE user_id = :u"
            ),
            {"t": old, "u": str(user.user_id)},
        )
        await connection.execute(
            text(
                "INSERT INTO platform.rate_limit_counters (key, window_start, count) "
                "VALUES ('old', :t, 1)"
            ),
            {"t": old},
        )
    fresh = await seeder.user("awake")
    await prune_handler(app_engine, SystemClock())(Job(UUID(int=1), "platform.prune", {}, 1, 1))
    assert (await api.call("GET", "/v1/me", token=user.token)).status_code == 401
    assert (await api.call("GET", "/v1/me", token=fresh.token)).status_code == 200
    counters = await count(
        app_engine, "SELECT count(*) FROM platform.rate_limit_counters WHERE key = 'old'"
    )
    assert counters == 0


async def test_the_seller_statement_shows_ready_and_paid_out_money(
    api: Api, seeder: Seeder, commerce: Commerce, driver: Driver
) -> None:
    shop = await completed_order(api, seeder, commerce, driver)
    assert shop.owner.user_id is not None
    before = (await api.call("GET", "/v1/seller/payouts", token=shop.owner.token)).json()
    assert before["ready_orders"] == 1
    assert before["ready_paise"] > 0
    assert before["payouts"] == []
    context = TenantContext(ActorRole.SELLER, shop.owner.user_id, shop.store.id)
    await commerce.payouts.pay(context, shop.store.id)
    after = (await api.call("GET", "/v1/seller/payouts", token=shop.owner.token)).json()
    assert (after["ready_paise"], after["ready_orders"]) == (0, 0)
    assert after["paid_out_paise"] == before["ready_paise"]
    assert [(p["status"], p["orders"]) for p in after["payouts"]] == [("paid", 1)]
    buyer = await seeder.user("buyer")
    assert (await api.call("GET", "/v1/seller/payouts", token=buyer.token)).status_code == 404


async def test_the_payout_statement_refuses_anyone_but_a_seller(
    seeder: Seeder, commerce: Commerce
) -> None:
    buyer = await seeder.user("buyer")
    assert buyer.user_id is not None
    with pytest.raises(NotASellerError):
        await commerce.payouts.statement(TenantContext(ActorRole.BUYER, buyer.user_id))
