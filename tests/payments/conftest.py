from dataclasses import dataclass
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from haatly.catalog.public import Variant
from haatly.ledger.public import (
    IntentApplier,
    LedgerGateway,
    LedgerSettings,
    Reconciler,
    SqlLedgerUnitOfWorkFactory,
    ledger_job_handlers,
)
from haatly.ordering.public import CheckoutLine, Delivery
from haatly.payments.public import (
    CheckoutOutcome,
    CheckoutResult,
    FakeRazorpay,
    PaymentSettings,
    hex_hmac,
)
from haatly.platform.public import (
    DELIVER_EVENT_JOB,
    IDEMPOTENCY_HEADER,
    ActorRole,
    EventDelivery,
    Job,
    JobRunner,
    JsonObject,
    OutboxRelay,
    SqlUnitOfWorkFactory,
    SystemClock,
    TenantContext,
    Uuid7Source,
)
from haatly.services import Commerce, build_commerce, commerce_consumers, commerce_subscriptions
from haatly.stores.public import Store, StoreStatus
from tests.world import Actor, Api, Seeder

WEBHOOK = "/v1/webhooks/razorpay"
SYSTEM_SQL = "SELECT set_config('app.role', 'system', true)"


def no_jitter() -> float:
    return 0.0


@dataclass
class Driver:
    engine: AsyncEngine
    relay: OutboxRelay
    runner: JobRunner

    async def release_delayed_jobs(self) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(text(SYSTEM_SQL))
            await connection.execute(
                text(
                    "UPDATE platform.jobs SET run_after = :now "
                    "WHERE status = 'queued' AND run_after > :now"
                ),
                {"now": SystemClock().now()},
            )

    async def drain(self, rounds: int = 30) -> None:
        for _ in range(rounds):
            await self.release_delayed_jobs()
            relayed = await self.relay.relay_batch()
            ran = await self.runner.run_batch()
            if relayed == 0 and ran == 0:
                return
        raise AssertionError("the outbox and jobs did not settle")


@pytest.fixture
def commerce(api: Api) -> Commerce:
    built: Commerce = api.app.state.commerce
    return built


@pytest.fixture
def driver(app_engine: AsyncEngine, api: Api, commerce: Commerce) -> Driver:
    clock = SystemClock()
    ids = Uuid7Source(clock)
    uow_factory = SqlUnitOfWorkFactory(app_engine)
    gateway: LedgerGateway = api.app.state.ledger
    applier = IntentApplier(SqlLedgerUnitOfWorkFactory(app_engine), gateway, ids, clock)
    reconciler = Reconciler(SqlLedgerUnitOfWorkFactory(app_engine), gateway, applier, clock)
    delivery = EventDelivery(uow_factory, clock, commerce_consumers(ids, clock))
    handlers = (
        {DELIVER_EVENT_JOB: delivery}
        | ledger_job_handlers(applier, reconciler)
        | commerce.handlers()
    )
    runner = JobRunner(uow_factory, clock, handlers, no_jitter, batch_size=100)
    return Driver(
        app_engine, OutboxRelay(uow_factory, ids, clock, commerce_subscriptions()), runner
    )


SHORT_HOLD_SECONDS = 2


@pytest.fixture
def short_commerce(
    api: Api,
    app_engine: AsyncEngine,
    ledger_settings: LedgerSettings,
    payment_settings: PaymentSettings,
) -> Commerce:
    quick = payment_settings.model_copy(update={"order_hold_seconds": SHORT_HOLD_SECONDS})
    return build_commerce(app_engine, api.app.state.ledger, fake_of(api), ledger_settings, quick)


async def place_short(commerce: Commerce, buyer: Actor, shop: "Shop") -> CheckoutResult:
    assert buyer.user_id is not None
    context = TenantContext(ActorRole.BUYER, buyer.user_id)
    lines = [CheckoutLine(shop.variant.id, 1)]
    delivery = Delivery("12 MG Road, Bengaluru", "560001")
    result = await commerce.checkout.start(context, shop.store.id, lines, delivery)
    assert result.outcome is CheckoutOutcome.PLACED
    return result


async def run_job(driver: "Driver", kind: str, payload: JsonObject | None = None) -> None:
    await driver.runner.handlers[kind](Job(UUID(int=1), kind, payload or {}, 1, 1))


@dataclass(frozen=True)
class Shop:
    owner: Actor
    store: Store
    variant: Variant
    price: int


async def open_shop(seeder: Seeder, api: Api, name: str, stock: int, price: int = 50_000) -> Shop:
    owner = await seeder.user(name)
    store = await seeder.store(owner, StoreStatus.ACTIVE, published=True)
    variant = await seeder.variant(await seeder.product(store), price)
    shop = Shop(owner, store, variant, price)
    if stock:
        await receive(api, shop, stock)
    return shop


async def receive(api: Api, shop: Shop, quantity: int) -> None:
    response = await api.call(
        "POST",
        f"/v1/seller/variants/{shop.variant.id}/stock/receipts",
        token=shop.owner.token,
        json={"quantity": quantity},
        headers={IDEMPOTENCY_HEADER: f"receipt-{shop.variant.id}-{quantity}"},
    )
    assert response.status_code == 201, response.text


def checkout_body(shop: Shop, quantity: int = 1) -> dict[str, Any]:
    return {
        "store_id": str(shop.store.id),
        "lines": [{"variant_id": str(shop.variant.id), "quantity": quantity}],
        "delivery_address": "12 MG Road, Bengaluru",
        "delivery_pin": "560001",
    }


async def check_out(api: Api, buyer: Actor, body: dict[str, Any], key: str) -> Any:
    return await api.call(
        "POST", "/v1/checkout", token=buyer.token, json=body, headers={IDEMPOTENCY_HEADER: key}
    )


async def send_webhook(api: Api, payload: bytes, secret: str, event_id: str | None) -> Any:
    headers = {
        "X-Razorpay-Signature": hex_hmac(secret, payload),
        "Content-Type": "application/json",
    }
    if event_id is not None:
        headers["x-razorpay-event-id"] = event_id
    return await api.client.post(WEBHOOK, content=payload, headers=headers)


async def count(engine: AsyncEngine, sql: str, **params: object) -> int:
    async with engine.begin() as connection:
        await connection.execute(text(SYSTEM_SQL))
        return int((await connection.execute(text(sql), params)).scalar_one())


async def order_status(engine: AsyncEngine, order_id: UUID | str) -> str:
    async with engine.begin() as connection:
        await connection.execute(text(SYSTEM_SQL))
        return str(
            (
                await connection.execute(
                    text("SELECT status FROM ordering.orders WHERE id = :o"), {"o": str(order_id)}
                )
            ).scalar_one()
        )


def fake_of(api: Api) -> FakeRazorpay:
    provider = api.app.state.commerce.checkout.provider
    assert isinstance(provider, FakeRazorpay)
    return provider
