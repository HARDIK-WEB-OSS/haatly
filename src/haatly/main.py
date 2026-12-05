from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from haatly.catalog.public import (
    Catalog,
    SqlCatalogUnitOfWorkFactory,
    catalog_router,
    images_router,
    media_router,
    product_images,
)
from haatly.discovery.public import Discovery, SqlDiscoveryUnitOfWorkFactory, discovery_router
from haatly.identity.public import (
    Accounts,
    Argon2idHasher,
    PasswordHasher,
    Recovery,
    SecretTokens,
    SqlIdentityUnitOfWorkFactory,
    identity_router,
)
from haatly.inventory.public import Availability, SqlInventoryUnitOfWorkFactory, inventory_router
from haatly.ledger.public import LedgerGateway, LedgerSettings, open_tigerbeetle
from haatly.membership.public import (
    Memberships,
    SqlMembershipUnitOfWorkFactory,
    membership_router,
)
from haatly.ordering.public import ordering_router
from haatly.payments.public import (
    WEBHOOK_PATH,
    PaymentProvider,
    PaymentSettings,
    ProviderKind,
    SqlPaymentsUnitOfWorkFactory,
    admin_operations_router,
    aftercare_router,
    payments_router,
)
from haatly.payouts.public import payouts_router
from haatly.platform.public import (
    DbRole,
    EmailSender,
    EmailSettings,
    IdempotencyGate,
    ObjectStore,
    ObjectStoreSettings,
    OriginCheckMiddleware,
    RateLimiter,
    RequestIdMiddleware,
    Settings,
    SqlUnitOfWorkFactory,
    StoreApproval,
    SystemClock,
    Uuid7Source,
    configure_logging,
    create_engine,
    database_url,
    email_sender,
    open_object_store,
    register_error_handlers,
)
from haatly.platform.public import router as platform_router
from haatly.reconciliation.public import SqlReconciliationUnitOfWorkFactory, reconciliation_router
from haatly.services import Commerce, build_commerce, payment_provider
from haatly.shopping.public import Shopping, SqlShoppingUnitOfWorkFactory, shopping_router
from haatly.stores.public import (
    AdminDesk,
    Callers,
    SqlAdminUnitOfWorkFactory,
    SqlCallerUnitOfWorkFactory,
    SqlStoresUnitOfWorkFactory,
    Stores,
    admin_desk_router,
    store_fee_router,
    stores_router,
)
from haatly.web.public import install_web

API_PREFIX = "/v1"


def attach_services(
    app: FastAPI,
    engine: AsyncEngine,
    hasher: PasswordHasher,
    sender: EmailSender,
    settings: Settings,
) -> None:
    origin = settings.public_origin
    clock = SystemClock()
    ids = Uuid7Source(clock)
    tokens = SecretTokens()
    limiter = RateLimiter(SqlUnitOfWorkFactory(engine), clock)
    app.state.idempotency = IdempotencyGate(SqlUnitOfWorkFactory(engine), clock)
    app.state.accounts = Accounts(
        SqlIdentityUnitOfWorkFactory(engine), hasher, tokens, limiter, ids, clock
    )
    auto_approve = settings.store_approval is StoreApproval.AUTO
    app.state.stores = Stores(SqlStoresUnitOfWorkFactory(engine), ids, clock, auto_approve)
    app.state.callers = Callers(SqlCallerUnitOfWorkFactory(engine), clock)
    app.state.memberships = Memberships(
        SqlMembershipUnitOfWorkFactory(engine), tokens, ids, clock, limiter
    )
    app.state.catalog = Catalog(SqlCatalogUnitOfWorkFactory(engine), ids, clock)
    app.state.discovery = Discovery(SqlDiscoveryUnitOfWorkFactory(engine), clock)
    app.state.shopping = Shopping(SqlShoppingUnitOfWorkFactory(engine), ids, clock)
    app.state.admin_desk = AdminDesk(SqlAdminUnitOfWorkFactory(engine), ids, clock)
    app.state.recovery = Recovery(
        SqlIdentityUnitOfWorkFactory(engine),
        hasher,
        tokens,
        limiter,
        sender,
        ids,
        clock,
        origin,
    )


def attach_commerce(app: FastAPI, commerce: Commerce) -> None:
    app.state.commerce = commerce
    app.state.stock = commerce.stock
    app.state.order_desk = commerce.order_desk
    app.state.checkout = commerce.checkout
    app.state.payment_desk = commerce.payment_desk
    app.state.webhook_inbox = commerce.webhook_inbox
    app.state.seller_refunds = commerce.seller_refunds
    app.state.payouts = commerce.payouts
    app.state.availability = Availability(SqlInventoryUnitOfWorkFactory(app.state.engine))
    app.state.returns = commerce.returns
    app.state.payments_uow = SqlPaymentsUnitOfWorkFactory(app.state.engine)
    app.state.reconciliation_uow = SqlReconciliationUnitOfWorkFactory(app.state.engine)


@asynccontextmanager
async def provider_for(
    settings: PaymentSettings, given: PaymentProvider | None
) -> AsyncIterator[PaymentProvider]:
    if given is not None:
        yield given
        return
    async with payment_provider(settings) as opened:
        yield opened


@dataclass(frozen=True)
class Adapters:
    provider: PaymentProvider | None = None
    email: EmailSender | None = None
    objects: ObjectStore | None = None


CORE_ROUTERS = (
    identity_router,
    stores_router,
    membership_router,
    images_router,
    catalog_router,
    discovery_router,
    shopping_router,
    admin_desk_router,
)
COMMERCE_ROUTERS = (
    inventory_router,
    ordering_router,
    payments_router,
    admin_operations_router,
    aftercare_router,
    reconciliation_router,
    store_fee_router,
    payouts_router,
)


@dataclass(frozen=True)
class CommercePlan:
    payments: PaymentSettings | None
    provider: PaymentProvider | None


@asynccontextmanager
async def commerce_attached(
    app: FastAPI, gateway: LedgerGateway, ledger: LedgerSettings, plan: CommercePlan
) -> AsyncIterator[None]:
    if plan.payments is None:
        yield
        return
    async with provider_for(plan.payments, plan.provider) as opened:
        commerce = build_commerce(app.state.engine, gateway, opened, ledger, plan.payments)
        attach_commerce(app, commerce)
        yield


def include_routes(app: FastAPI, checkout: bool, simulated: bool) -> None:
    app.include_router(platform_router)
    app.include_router(media_router)
    versioned = CORE_ROUTERS + (COMMERCE_ROUTERS if checkout else ())
    for router in versioned:
        app.include_router(router, prefix=API_PREFIX)
    install_web(app, checkout=checkout, simulated_payments=simulated)


def simulated_payments(settings: Settings, payments: PaymentSettings | None) -> bool:
    if payments is None or settings.environment.production_like:
        return False
    return payments.payments_provider is ProviderKind.FAKE


def create_app(
    settings: Settings | None = None,
    hasher: PasswordHasher | None = None,
    ledger: LedgerSettings | None = None,
    payments: PaymentSettings | None = None,
    adapters: Adapters | None = None,
) -> FastAPI:
    resolved = settings or Settings()
    if resolved.environment.production_like:
        configure_logging()
    checkout = resolved.feature_checkout
    chosen = adapters or Adapters()
    plan = CommercePlan((payments or PaymentSettings()) if checkout else None, chosen.provider)
    engine = create_engine(database_url(resolved, DbRole.APP))

    @asynccontextmanager
    async def lifespan(started: FastAPI) -> AsyncIterator[None]:
        try:
            resolved_ledger = ledger or LedgerSettings()
            async with (
                open_tigerbeetle(resolved_ledger) as gateway,
                open_object_store(ObjectStoreSettings(), chosen.objects) as objects,
                commerce_attached(started, gateway, resolved_ledger, plan),
            ):
                clock = SystemClock()
                started.state.images = product_images(engine, objects, Uuid7Source(clock), clock)
                started.state.ledger = gateway
                started.state.readiness_probes["ledger"] = gateway.is_reachable
                yield
        finally:
            await engine.dispose()

    exposes_docs = not resolved.environment.production_like
    app = FastAPI(
        title="Haatly",
        lifespan=lifespan,
        docs_url="/docs" if exposes_docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if exposes_docs else None,
    )
    app.state.engine = engine
    app.state.readiness_probes = {}
    app.state.settings = resolved
    sender = chosen.email or email_sender(EmailSettings())
    attach_services(app, engine, hasher or Argon2idHasher(), sender, resolved)
    register_error_handlers(app)
    app.add_middleware(
        OriginCheckMiddleware,
        allowed_origin=resolved.public_origin,
        exempt_paths=(API_PREFIX + WEBHOOK_PATH,) if checkout else (),
    )
    app.add_middleware(RequestIdMiddleware)
    if resolved.trusted_proxy_list:
        app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=resolved.trusted_proxy_list)
    include_routes(app, checkout, simulated_payments(resolved, plan.payments))
    return app
