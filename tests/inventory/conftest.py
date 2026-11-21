from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from haatly.catalog.public import Variant
from haatly.inventory.public import (
    Holds,
    SqlInventoryUnitOfWorkFactory,
    Stock,
    stock_levels_consumer,
)
from haatly.ledger.public import (
    INTENT_SETTLED,
    IntentApplier,
    LedgerGateway,
    LedgerSettings,
    SqlLedgerUnitOfWorkFactory,
    open_tigerbeetle,
)
from haatly.platform.public import (
    SYSTEM,
    ActorRole,
    SqlUnitOfWorkFactory,
    SystemClock,
    TenantContext,
    Uuid7Source,
)
from haatly.stores.public import Store, StoreStatus
from tests.world import Actor, Seeder

BACKSTOP = timedelta(seconds=30)


@dataclass(frozen=True)
class Shop:
    owner: Actor
    store: Store
    variant: Variant

    @property
    def context(self) -> TenantContext:
        return TenantContext(ActorRole.SELLER, self.owner.user_id, self.store.id)


async def open_shop(seeder: Seeder, name: str) -> Shop:
    owner = await seeder.user(name)
    store = await seeder.store(owner, StoreStatus.ACTIVE, published=True)
    variant = await seeder.variant(await seeder.product(store), 50_000)
    return Shop(owner, store, variant)


async def project(engine: AsyncEngine) -> int:
    consume = stock_levels_consumer(SystemClock())
    async with SqlUnitOfWorkFactory(engine)(SYSTEM) as uow:
        events = await uow.outbox.claim_unpublished(1000)
        settled = [event for event in events if event.topic == INTENT_SETTLED]
        for event in settled:
            await consume(uow, event)
    return len(settled)


@pytest.fixture
async def gateway(ledger_settings: LedgerSettings) -> AsyncIterator[LedgerGateway]:
    async with open_tigerbeetle(ledger_settings) as opened:
        yield opened


@pytest.fixture
def ids() -> Uuid7Source:
    return Uuid7Source(SystemClock())


@pytest.fixture
def inventory_uow_factory(app_engine: AsyncEngine) -> SqlInventoryUnitOfWorkFactory:
    return SqlInventoryUnitOfWorkFactory(app_engine)


@pytest.fixture
def applier(app_engine: AsyncEngine, gateway: LedgerGateway, ids: Uuid7Source) -> IntentApplier:
    return IntentApplier(SqlLedgerUnitOfWorkFactory(app_engine), gateway, ids, SystemClock())


@pytest.fixture
def stock(
    inventory_uow_factory: SqlInventoryUnitOfWorkFactory, applier: IntentApplier, ids: Uuid7Source
) -> Stock:
    return Stock(inventory_uow_factory, applier, ids, SystemClock(), BACKSTOP)


@pytest.fixture
def holds(ids: Uuid7Source) -> Holds:
    return Holds(ids, SystemClock(), BACKSTOP)
