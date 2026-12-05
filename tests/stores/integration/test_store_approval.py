import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from haatly.platform.public import ActorRole, SystemClock, TenantContext, Uuid7Source
from haatly.stores.public import SqlStoresUnitOfWorkFactory, Store, Stores, StoreStatus
from tests.stores.integration.test_stores import system_rows
from tests.world import Seeder, unique

pytestmark = pytest.mark.anyio

AUDIT = "SELECT action, actor_role, details FROM platform.audit_log WHERE subject_id = :id"


def stores_of(engine: AsyncEngine, *, auto_approve: bool) -> Stores:
    clock = SystemClock()
    return Stores(SqlStoresUnitOfWorkFactory(engine), Uuid7Source(clock), clock, auto_approve)


async def opened(seeder: Seeder, engine: AsyncEngine, *, auto: bool, verified: bool) -> Store:
    owner = await seeder.user("owner")
    context = TenantContext(ActorRole.BUYER, owner.user_id)
    stores = stores_of(engine, auto_approve=auto)
    return await stores.create(context, "Weaves", unique("weaves"), owner_verified=verified)


async def test_auto_mode_activates_a_verified_owners_store_unpublished_and_audits_it(
    seeder: Seeder, app_engine: AsyncEngine
) -> None:
    store = await opened(seeder, app_engine, auto=True, verified=True)
    assert (store.status, store.is_published) == (StoreStatus.ACTIVE, False)
    audit = await system_rows(app_engine, AUDIT, id=store.id)
    assert audit == [("store.auto_approved", "system", {"status": "active", "via": "auto"})]


@pytest.mark.parametrize(("auto", "verified"), [(True, False), (False, True)])
async def test_manual_mode_or_an_unverified_owner_leaves_the_store_pending(
    seeder: Seeder, app_engine: AsyncEngine, auto: bool, verified: bool
) -> None:
    store = await opened(seeder, app_engine, auto=auto, verified=verified)
    assert store.status is StoreStatus.PENDING
    assert await system_rows(app_engine, AUDIT, id=store.id) == []


async def test_approve_pending_activates_every_pending_store_once(
    seeder: Seeder, app_engine: AsyncEngine
) -> None:
    first = await opened(seeder, app_engine, auto=False, verified=True)
    second = await opened(seeder, app_engine, auto=False, verified=True)
    stores = stores_of(app_engine, auto_approve=False)
    approved = await stores.approve_pending({"via": "approve-pending"})
    assert {first.id, second.id} <= {store.id for store in approved}
    assert all(store.status is StoreStatus.ACTIVE for store in approved)
    assert await stores.approve_pending({"via": "approve-pending"}) == []
    audit = await system_rows(app_engine, AUDIT, id=first.id)
    assert audit == [("store.approve", "system", {"status": "active", "via": "approve-pending"})]
