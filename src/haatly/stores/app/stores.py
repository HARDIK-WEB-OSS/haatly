import logging
from dataclasses import dataclass
from uuid import UUID

from haatly.platform.kernel import (
    SYSTEM,
    ActorRole,
    AuditAction,
    Clock,
    Cursor,
    IdSource,
    Page,
    TenantContext,
    page_of,
    record_audit,
)
from haatly.stores.app.ports import StoresUnitOfWorkFactory
from haatly.stores.domain.model import (
    PriceVisibility,
    Store,
    StoreChanges,
    StoreStatus,
    check_slug,
)

ADMIN_TRANSITIONS = {
    "approve": (StoreStatus.PENDING, StoreStatus.ACTIVE),
    "suspend": (StoreStatus.ACTIVE, StoreStatus.SUSPENDED),
    "reinstate": (StoreStatus.SUSPENDED, StoreStatus.ACTIVE),
}
logger = logging.getLogger("haatly.stores")
AUTO_APPROVED = "store.auto_approved"
BULK_APPROVED = "store.approve"


class StoreNotFoundError(LookupError):
    pass


def store_key(store: Store) -> Cursor:
    return Cursor(store.created_at, store.id)


MAX_FEE_BPS = 10_000
PENDING_BATCH = 200


class InvalidFeeError(ValueError):
    pass


class NotAllowedError(PermissionError):
    pass


class AdminCannotOpenStoreError(PermissionError):
    pass


@dataclass
class Stores:
    uow_factory: StoresUnitOfWorkFactory
    ids: IdSource
    clock: Clock
    auto_approve: bool = False

    async def create(
        self, context: TenantContext, name: str, raw_slug: str, *, owner_verified: bool = False
    ) -> Store:
        if context.role is ActorRole.ADMIN:
            raise AdminCannotOpenStoreError
        if context.role is not ActorRole.BUYER or context.user_id is None:
            raise NotAllowedError
        store = Store(
            id=self.ids.new_id(),
            owner_user_id=context.user_id,
            name=name,
            slug=check_slug(raw_slug),
            description="",
            status=StoreStatus.PENDING,
            is_published=False,
            price_visibility=PriceVisibility.PUBLIC,
            created_at=self.clock.now(),
        )
        async with self.uow_factory(context) as uow:
            await uow.stores.add(store)
        if not (self.auto_approve and owner_verified):
            return store
        try:
            return await self.activate(store, AUTO_APPROVED, {"via": "auto"}) or store
        except Exception:
            logger.exception(
                "auto-approval failed; store left pending", extra={"store": str(store.id)}
            )
            return store

    async def activate(self, store: Store, action: str, details: dict[str, str]) -> Store | None:
        async with self.uow_factory(SYSTEM) as uow:
            active = await uow.stores.set_status(
                store.id, StoreStatus.PENDING, StoreStatus.ACTIVE, self.clock.now()
            )
            if active is None:
                return None
            what = AuditAction(
                action, "store", store.id, {"status": active.status.value, **details}
            )
            await record_audit(uow, self.ids, self.clock, what)
        return active

    async def approve_pending(self, details: dict[str, str]) -> list[Store]:
        approved: list[Store] = []
        while batch := await self.pending_batch():
            results = [await self.activate(store, BULK_APPROVED, details) for store in batch]
            approved.extend(store for store in results if store is not None)
        return approved

    async def pending_batch(self) -> list[Store]:
        async with self.uow_factory(SYSTEM) as uow:
            return list(await uow.stores.with_status(StoreStatus.PENDING, PENDING_BATCH, None))

    async def visible(self, context: TenantContext, store_id: UUID) -> Store:
        async with self.uow_factory(context) as uow:
            store = await uow.stores.get(store_id)
        if store is None or not (
            store.is_live or store.id == context.store_id or context.role is ActorRole.ADMIN
        ):
            raise StoreNotFoundError
        return store

    async def own(self, context: TenantContext) -> Store:
        if context.role is not ActorRole.SELLER or context.store_id is None:
            raise StoreNotFoundError
        async with self.uow_factory(context) as uow:
            store = await uow.stores.get(context.store_id)
        if store is None:
            raise StoreNotFoundError
        return store

    async def update_own(self, context: TenantContext, changes: StoreChanges) -> Store:
        own = await self.own(context)
        async with self.uow_factory(context) as uow:
            updated = await uow.stores.update(own.id, changes, self.clock.now())
        if updated is None:
            raise StoreNotFoundError
        return updated

    async def by_status(
        self, context: TenantContext, status: StoreStatus, limit: int, after: Cursor | None
    ) -> Page[Store]:
        if context.role is not ActorRole.ADMIN:
            raise NotAllowedError
        async with self.uow_factory(context) as uow:
            rows = await uow.stores.with_status(status, limit, after)
        return page_of(rows, limit, store_key)

    async def set_platform_fee(self, context: TenantContext, store_id: UUID, bps: int) -> int:
        if context.role is not ActorRole.ADMIN:
            raise NotAllowedError
        if isinstance(bps, bool) or not 0 <= bps <= MAX_FEE_BPS:
            raise InvalidFeeError
        async with self.uow_factory(context) as uow:
            if not await uow.stores.set_platform_fee(store_id, bps, self.clock.now()):
                raise StoreNotFoundError
            details = {"platform_fee_bps": bps}
            what = AuditAction("store.platform_fee_changed", "store", store_id, details)
            await record_audit(uow, self.ids, self.clock, what)
        return bps

    async def moderate(self, context: TenantContext, store_id: UUID, action: str) -> Store:
        if context.role is not ActorRole.ADMIN:
            raise NotAllowedError
        expected, status = ADMIN_TRANSITIONS[action]
        async with self.uow_factory(context) as uow:
            store = await uow.stores.set_status(store_id, expected, status, self.clock.now())
            if store is None:
                raise StoreNotFoundError
            what = AuditAction(f"store.{action}", "store", store_id, {"status": status.value})
            await record_audit(uow, self.ids, self.clock, what)
        return store
