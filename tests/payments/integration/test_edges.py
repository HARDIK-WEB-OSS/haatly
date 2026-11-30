import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from haatly.ledger.public import IntentStatus, LedgerUnavailableError
from haatly.ordering.public import CheckoutLine, Delivery, Placer
from haatly.payments.public import (
    CaptureResult,
    CheckoutOutcome,
    Poller,
    ProviderOrder,
    ProviderRefund,
    ProviderRejectedError,
    ProviderUnavailableError,
    RecordMissingError,
    RefundAsk,
    SqlPaymentsUnitOfWorkFactory,
    found,
    on_order_changed,
)
from haatly.platform.public import (
    SYSTEM,
    ActorRole,
    FrozenClock,
    Job,
    SystemClock,
    TenantContext,
    Uuid7Source,
)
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
    send_webhook,
)
from tests.world import Actor, Api, Seeder

pytestmark = pytest.mark.anyio

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
SECRET = "whsec_test_0123456789"
DELIVERY = Delivery("12 MG Road, Bengaluru", "560001")


class StubApplier:
    def __init__(self, outcome: IntentStatus | None) -> None:
        self.outcome = outcome

    async def apply(self, intent_id: UUID, context: TenantContext) -> IntentStatus:
        if self.outcome is None:
            raise LedgerUnavailableError
        return self.outcome


def context_of(actor: Actor) -> TenantContext:
    assert actor.user_id is not None
    return TenantContext(ActorRole.BUYER, actor.user_id)


async def shop_and_buyer(api: Api, seeder: Seeder) -> tuple[Shop, Actor]:
    return await open_shop(seeder, api, "seller", stock=5), await seeder.user("buyer")


def test_found_returns_a_value_and_refuses_none() -> None:
    assert found(3) == 3
    with pytest.raises(RecordMissingError):
        found(None)


@pytest.mark.parametrize("outcome", [None, IntentStatus.PENDING, IntentStatus.FLAGGED])
async def test_an_unsettled_hold_leaves_the_order_waiting(
    api: Api, seeder: Seeder, commerce: Commerce, outcome: IntentStatus | None
) -> None:
    shop, buyer = await shop_and_buyer(api, seeder)
    checkout = replace(commerce.checkout, applier=StubApplier(outcome))
    lines = [CheckoutLine(shop.variant.id, 1)]
    result = await checkout.start(context_of(buyer), shop.store.id, lines, DELIVERY)
    assert result.outcome is CheckoutOutcome.LEDGER_PENDING
    assert result.payment.provider_order_id is None


async def test_a_ledger_outage_answers_202(api: Api, seeder: Seeder, commerce: Commerce) -> None:
    shop, buyer = await shop_and_buyer(api, seeder)
    api.app.state.checkout = replace(commerce.checkout, applier=StubApplier(None))
    response = await check_out(api, buyer, checkout_body(shop), "k")
    assert response.status_code == 202
    assert response.json()["order"]["status"] == "pending_payment"


async def test_out_of_stock_twice_changes_the_order_once(
    api: Api, seeder: Seeder, commerce: Commerce, app_engine: AsyncEngine
) -> None:
    shop, buyer = await shop_and_buyer(api, seeder)
    checkout = replace(commerce.checkout, applier=StubApplier(IntentStatus.REJECTED))
    lines = [CheckoutLine(shop.variant.id, 1)]
    result = await checkout.start(context_of(buyer), shop.store.id, lines, DELIVERY)
    assert result.outcome is CheckoutOutcome.OUT_OF_STOCK
    again = await checkout.out_of_stock(context_of(buyer), result.order, result.payment)
    assert again.order.status.value == "cancelled"
    assert again.payment.status.value == "failed"
    events = await count(
        app_engine,
        "SELECT count(*) FROM ordering.order_events WHERE order_id = :o",
        o=str(result.order.id),
    )
    assert events == 1


async def test_the_retry_job_closes_a_payment_whose_order_is_gone(
    api: Api, seeder: Seeder, driver: Driver
) -> None:
    shop, buyer = await shop_and_buyer(api, seeder)
    fake_of(api).unavailable = True
    placed = (await check_out(api, buyer, checkout_body(shop), "k")).json()
    fake_of(api).unavailable = False
    order_id = placed["order"]["id"]
    cancelled = await api.call("POST", f"/v1/orders/{order_id}/cancel", token=buyer.token)
    assert cancelled.status_code == 200
    await driver.drain()
    payment = (await api.call("GET", f"/v1/orders/{order_id}/payment", token=buyer.token)).json()
    assert payment["status"] == "failed"
    assert payment["provider_order_id"] is None
    assert fake_of(api).orders == {}


async def test_a_provider_order_that_does_not_match_is_refused(
    api: Api, seeder: Seeder, commerce: Commerce
) -> None:
    shop, buyer = await shop_and_buyer(api, seeder)
    fake = fake_of(api)

    async def wrong_amount(amount_paise: int, receipt: str) -> ProviderOrder:
        return ProviderOrder("order_Wrong0001", receipt, amount_paise + 1, "created")

    fake.create_order = wrong_amount  # type: ignore[method-assign]
    response = await check_out(api, buyer, checkout_body(shop), "k")
    assert response.status_code == 201
    assert response.json()["payment"]["provider_order_id"] is None


async def test_a_rejected_provider_order_is_left_to_the_job(api: Api, seeder: Seeder) -> None:
    shop, buyer = await shop_and_buyer(api, seeder)

    async def rejected(amount_paise: int, receipt: str) -> ProviderOrder:
        raise ProviderRejectedError("BAD_REQUEST_ERROR")

    fake_of(api).create_order = rejected  # type: ignore[method-assign]
    response = await check_out(api, buyer, checkout_body(shop), "k")
    assert response.status_code == 201
    assert response.json()["payment"]["status"] == "awaiting_provider_order"


async def test_a_capture_for_an_unknown_provider_order_changes_nothing(commerce: Commerce) -> None:
    result = await commerce.captures.record("order_Unknown0001", "pay_X", 100)
    assert result is CaptureResult.UNKNOWN_ORDER


async def test_a_second_capture_is_already_recorded(
    api: Api, seeder: Seeder, commerce: Commerce
) -> None:
    shop, buyer = await shop_and_buyer(api, seeder)
    placed = (await check_out(api, buyer, checkout_body(shop), "k")).json()
    provider_order_id = placed["payment"]["provider_order_id"]
    first = await commerce.captures.record(provider_order_id, "pay_First0001", shop.price)
    second = await commerce.captures.record(provider_order_id, "pay_First0001", shop.price)
    assert (first, second) == (CaptureResult.PAID, CaptureResult.ALREADY_RECORDED)


async def test_the_poller_ignores_attempts_that_were_not_captured(
    api: Api, seeder: Seeder, commerce: Commerce, app_engine: AsyncEngine
) -> None:
    shop, buyer = await shop_and_buyer(api, seeder)
    placed = (await check_out(api, buyer, checkout_body(shop), "k")).json()
    fake = fake_of(api)
    attempt = fake.pay(placed["payment"]["provider_order_id"])
    fake.payments[attempt.id] = replace(attempt, status="failed")
    later = FrozenClock(SystemClock().now() + timedelta(minutes=5))
    poller = Poller(commerce.poller.uow_factory, fake, commerce.captures, later)
    await poller.poll(Job(UUID(int=1), "payments.poll", {}, 1, 1))
    assert await order_status(app_engine, placed["order"]["id"]) == "pending_payment"


async def capture_late(
    api: Api, seeder: Seeder, commerce: Commerce, driver: Driver
) -> dict[str, Any]:
    shop, buyer = await shop_and_buyer(api, seeder)
    placed: dict[str, Any] = (await check_out(api, buyer, checkout_body(shop), "k")).json()
    await commerce.captures.record(placed["payment"]["provider_order_id"], "pay_Odd00001", 1)
    return placed


async def test_a_refund_job_reuses_an_existing_refund_and_adopts_the_providers(
    api: Api, seeder: Seeder, commerce: Commerce, driver: Driver, app_engine: AsyncEngine
) -> None:
    fake = fake_of(api)
    fake.unavailable = False
    placed = await capture_late(api, seeder, commerce, driver)
    original = fake.create_refund
    calls: list[str] = []

    async def lost_answer(
        provider_payment_id: str, amount_paise: int, refund_id: str
    ) -> ProviderRefund:
        calls.append(refund_id)
        await original(provider_payment_id, amount_paise, refund_id)
        raise ProviderUnavailableError("answer lost")

    fake.create_refund = lost_answer  # type: ignore[method-assign]
    await driver.drain()
    assert len(calls) == 1
    assert len(fake.refunds) == 1
    assert await order_status(app_engine, placed["order"]["id"]) == "refunded"


async def test_a_refund_for_an_uncaptured_order_is_not_started(
    api: Api, seeder: Seeder, commerce: Commerce
) -> None:
    shop, buyer = await shop_and_buyer(api, seeder)
    placed = (await check_out(api, buyer, checkout_body(shop), "k")).json()
    payload = {
        "order_id": placed["order"]["id"],
        "reason": "test",
        "role": "buyer",
        "user_id": str(buyer.user_id),
        "store_id": None,
    }
    await commerce.refunds.start(Job(UUID(int=1), "payments.start_refund", payload, 1, 1))
    assert fake_of(api).refunds == {}


@pytest.mark.parametrize("receipt", [None, "not-a-uuid", str(uuid4())])
async def test_an_unknown_provider_refund_is_ignored(
    commerce: Commerce, receipt: str | None
) -> None:
    unknown = ProviderRefund("rfnd_Unknown01", "pay_X", 100, "processed", receipt)
    assert not await commerce.refunds.settle_from_provider(unknown)


async def test_a_failed_refund_keeps_the_order_waiting(
    api: Api, seeder: Seeder, commerce: Commerce, driver: Driver, app_engine: AsyncEngine
) -> None:
    fake_of(api).refunds_settle_at_once = False
    placed = await capture_late(api, seeder, commerce, driver)
    await driver.drain()
    refund = next(iter(fake_of(api).refunds.values()))
    raw = json.loads((FIXTURES / "refund_failed.json").read_text(encoding="utf-8"))
    raw["payload"]["refund"]["entity"].update(
        id=refund.id, payment_id=refund.payment_id, amount=refund.amount_paise, receipt=None
    )
    await send_webhook(api, json.dumps(raw).encode("utf-8"), SECRET, "e1")
    await driver.drain()
    assert await order_status(app_engine, placed["order"]["id"]) == "refund_pending"
    failed = await count(
        app_engine, "SELECT count(*) FROM payments.refunds WHERE status = 'failed'"
    )
    assert failed == 1


async def test_webhooks_without_an_event_id_dedupe_on_the_body(
    api: Api, driver: Driver, app_engine: AsyncEngine
) -> None:
    body = (FIXTURES / "payment_failed.json").read_bytes()
    for _ in range(3):
        assert (await send_webhook(api, body, SECRET, None)).status_code == 200
    await driver.drain()
    processed = await count(
        app_engine, "SELECT count(*) FROM payments.webhook_inbox WHERE status = 'processed'"
    )
    assert processed == 1


async def test_a_capture_without_an_order_and_a_redelivered_job_change_nothing(
    api: Api, driver: Driver, app_engine: AsyncEngine, commerce: Commerce
) -> None:
    raw = json.loads((FIXTURES / "payment_captured.json").read_text(encoding="utf-8"))
    raw["payload"]["payment"]["entity"].pop("order_id")
    await send_webhook(api, json.dumps(raw).encode("utf-8"), SECRET, "e1")
    await driver.drain()
    async with app_engine.begin() as connection:
        await connection.execute(text(SYSTEM_SQL))
        entry_id = (
            await connection.execute(text("SELECT id FROM payments.webhook_inbox"))
        ).scalar_one()
    job = Job(UUID(int=1), "payments.process_webhook", {"inbox_id": str(entry_id)}, 1, 1)
    await commerce.webhook_worker.process(job)
    missing = {"inbox_id": str(uuid4())}
    await commerce.webhook_worker.process(Job(UUID(int=2), "x", missing, 1, 1))
    processed = await count(
        app_engine, "SELECT count(*) FROM payments.webhook_inbox WHERE status = 'processed'"
    )
    assert processed == 1


async def test_checkout_answers_for_duplicate_lines_and_an_unknown_payment(
    api: Api, seeder: Seeder
) -> None:
    shop, buyer = await shop_and_buyer(api, seeder)
    body = checkout_body(shop)
    body["lines"] = body["lines"] * 2
    duplicated = await check_out(api, buyer, body, "k")
    assert duplicated.status_code == 422
    assert duplicated.json()["error"]["code"] == "invalid_checkout"
    missing = await api.call("GET", f"/v1/orders/{uuid4()}/payment", token=buyer.token)
    assert missing.status_code == 404


async def test_the_pay_page_shows_only_the_buyers_orders(api: Api, seeder: Seeder) -> None:
    shop, buyer = await shop_and_buyer(api, seeder)
    placed = (await check_out(api, buyer, checkout_body(shop), "k")).json()
    order_id = placed["order"]["id"]
    page = await api.call("GET", f"/pay?order={order_id}", token=buyer.token)
    assert page.status_code == 200
    assert f'data-pay-order="{order_id}"' in page.text
    assert "\u20b9500" in page.text
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    other = await seeder.user("other")
    hidden = await api.call("GET", f"/pay?order={order_id}", token=other.token)
    assert order_id not in hidden.text
    for name, kind in (("app.js", "javascript"), ("app.css", "css"), ("pay.js", "javascript")):
        static = await api.call("GET", f"/static/{name}")
        assert static.status_code == 200
        assert kind in static.headers["content-type"]
    for bad in ("secret.py", "../main.py", "..%2F..%2Fmain.py", "icons/../app.js.map"):
        assert (await api.call("GET", f"/static/{bad}")).status_code == 404


async def test_admins_see_and_retry_dead_jobs_and_dead_letters(
    api: Api, seeder: Seeder, app_engine: AsyncEngine, driver: Driver
) -> None:
    admin = await seeder.user("admin", admin=True)
    raw = json.loads((FIXTURES / "payment_captured.json").read_text(encoding="utf-8"))
    raw["payload"]["payment"]["entity"]["amount"] = "lots"
    await send_webhook(api, json.dumps(raw).encode("utf-8"), SECRET, "e1")
    await driver.drain()
    async with app_engine.begin() as connection:
        await connection.execute(text(SYSTEM_SQL))
        await connection.execute(
            text(
                "INSERT INTO platform.jobs (id, kind, payload, status, attempts, max_attempts, "
                "run_after, last_error, created_at, updated_at) VALUES (:id, 'demo', '{}', "
                "'dead', 3, 3, now(), 'boom', now(), now())"
            ),
            {"id": UUID(int=77)},
        )
    letters = (await api.call("GET", "/v1/admin/webhooks/dead-lettered", token=admin.token)).json()
    assert [letter["event_key"] for letter in letters] == ["id:e1"]
    assert "gaurav" not in json.dumps(letters)
    dead = (await api.call("GET", "/v1/admin/jobs/dead", token=admin.token)).json()
    assert [job["id"] for job in dead] == [str(UUID(int=77))]
    retried = await api.call("POST", f"/v1/admin/jobs/{UUID(int=77)}/retry", token=admin.token)
    assert retried.status_code == 202
    again = await api.call("POST", f"/v1/admin/jobs/{UUID(int=77)}/retry", token=admin.token)
    assert again.status_code == 404
    audits = await count(
        app_engine,
        "SELECT count(*) FROM platform.audit_log WHERE action = 'platform.job_retried'",
    )
    assert audits == 1
    buyer = await seeder.user("buyer")
    refused = await api.call("GET", "/v1/admin/jobs/dead", token=buyer.token)
    assert refused.status_code == 403


async def test_a_signed_json_array_is_400(api: Api, app_engine: AsyncEngine) -> None:
    response = await send_webhook(api, b"[1, 2]", SECRET, "evt_array")
    assert response.status_code == 400
    assert await count(app_engine, "SELECT count(*) FROM payments.webhook_inbox") == 0


async def test_a_refund_webhook_after_an_immediate_settlement_changes_nothing(
    api: Api, seeder: Seeder, commerce: Commerce, driver: Driver, app_engine: AsyncEngine
) -> None:
    placed = await capture_late(api, seeder, commerce, driver)
    await driver.drain()
    assert await order_status(app_engine, placed["order"]["id"]) == "refunded"
    refund = next(iter(fake_of(api).refunds.values()))
    assert await commerce.refunds.settle_from_provider(refund)
    events = await count(
        app_engine,
        "SELECT count(*) FROM ordering.order_events WHERE order_id = :o AND to_status = 'refunded'",
        o=placed["order"]["id"],
    )
    assert events == 1


async def test_a_refund_of_a_paid_order_leaves_it_paid_and_skips_other_refunds(
    api: Api, seeder: Seeder, commerce: Commerce, app_engine: AsyncEngine
) -> None:
    shop, buyer = await shop_and_buyer(api, seeder)
    placed = (await check_out(api, buyer, checkout_body(shop), "k")).json()
    provider_order_id = placed["payment"]["provider_order_id"]
    attempt = fake_of(api).pay(provider_order_id)
    await commerce.captures.record(provider_order_id, attempt.id, shop.price)
    await fake_of(api).create_refund(attempt.id, 100, "someone-elses-receipt")
    assert buyer.user_id is not None
    placer = Placer(ActorRole.BUYER, buyer.user_id, None)
    refund = await commerce.refunds.requested(
        placer, RefundAsk(UUID(placed["order"]["id"]), "goodwill", "seller:k")
    )
    assert refund is not None
    await commerce.refunds.submit(placer.context, refund)
    assert len(fake_of(api).refunds) == 2
    assert await order_status(app_engine, placed["order"]["id"]) == "paid"


async def test_the_refund_consumer_ignores_an_order_without_a_capture(
    api: Api, seeder: Seeder, app_engine: AsyncEngine
) -> None:
    shop, buyer = await shop_and_buyer(api, seeder)
    placed = (await check_out(api, buyer, checkout_body(shop), "k")).json()
    clock = SystemClock()
    async with SqlPaymentsUnitOfWorkFactory(app_engine)(SYSTEM) as uow:
        payload = {"order_id": placed["order"]["id"], "to": "refund_pending", "reason": "x"}
        await on_order_changed(uow, uow, Uuid7Source(clock), clock, payload)
    jobs = await count(
        app_engine, "SELECT count(*) FROM platform.jobs WHERE kind = 'payments.start_refund'"
    )
    assert jobs == 0


async def test_an_admin_sets_the_fee_and_checkout_snapshots_it(
    api: Api, seeder: Seeder, app_engine: AsyncEngine
) -> None:
    shop, buyer = await shop_and_buyer(api, seeder)
    admin = await seeder.user("admin", admin=True)
    path = f"/v1/admin/stores/{shop.store.id}/platform-fee"
    refused = await api.call("PUT", path, token=shop.owner.token, json={"platform_fee_bps": 1})
    assert refused.status_code == 403
    changed = await api.call("PUT", path, token=admin.token, json={"platform_fee_bps": 250})
    assert changed.json() == {"store_id": str(shop.store.id), "platform_fee_bps": 250}
    missing = f"/v1/admin/stores/{uuid4()}/platform-fee"
    unknown = await api.call("PUT", missing, token=admin.token, json={"platform_fee_bps": 1})
    assert unknown.status_code == 404
    placed = (await check_out(api, buyer, checkout_body(shop), "k")).json()
    await api.call("PUT", path, token=admin.token, json={"platform_fee_bps": 900})
    snapshotted = await count(
        app_engine,
        "SELECT platform_fee_bps FROM ordering.orders WHERE id = :o",
        o=placed["order"]["id"],
    )
    assert snapshotted == 250
    audits = await count(
        app_engine,
        "SELECT count(*) FROM platform.audit_log WHERE action = 'store.platform_fee_changed'",
    )
    assert audits == 2


async def seller_sets_fee(engine: AsyncEngine, shop: Shop) -> None:
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "SELECT set_config('app.role', 'seller', true), "
                "set_config('app.user_id', :u, true), set_config('app.store_id', :s, true)"
            ),
            {"u": str(shop.owner.user_id), "s": str(shop.store.id)},
        )
        await connection.execute(
            text("UPDATE stores.stores SET platform_fee_bps = 10 WHERE id = :s"),
            {"s": str(shop.store.id)},
        )


async def test_a_seller_cannot_change_its_own_fee_even_in_sql(
    api: Api, seeder: Seeder, app_engine: AsyncEngine
) -> None:
    shop, _ = await shop_and_buyer(api, seeder)
    with pytest.raises(DBAPIError, match="only an admin may change the platform fee"):
        await seller_sets_fee(app_engine, shop)
