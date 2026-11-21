from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from haatly.catalog.public import Catalog, SqlCatalogUnitOfWorkFactory, catalog_router
from haatly.discovery.public import Discovery, SqlDiscoveryUnitOfWorkFactory, discovery_router
from haatly.identity.public import (
    Accounts,
    Argon2idHasher,
    PasswordHasher,
    SecretTokens,
    SqlIdentityUnitOfWorkFactory,
    identity_router,
)
from haatly.inventory.public import SqlInventoryUnitOfWorkFactory, Stock, inventory_router
from haatly.ledger.public import (
    IntentApplier,
    LedgerSettings,
    SqlLedgerUnitOfWorkFactory,
    TigerBeetleGateway,
    open_tigerbeetle,
)
from haatly.membership.public import (
    Memberships,
    SqlMembershipUnitOfWorkFactory,
    membership_router,
)
from haatly.platform.public import (
    DbRole,
    Environment,
    IdempotencyGate,
    OriginCheckMiddleware,
    RateLimiter,
    RequestIdMiddleware,
    Settings,
    SqlUnitOfWorkFactory,
    SystemClock,
    Uuid7Source,
    create_engine,
    database_url,
    register_error_handlers,
)
from haatly.platform.public import router as platform_router
from haatly.stores.public import (
    Callers,
    SqlCallerUnitOfWorkFactory,
    SqlStoresUnitOfWorkFactory,
    Stores,
    stores_router,
)

API_PREFIX = "/v1"


def attach_services(app: FastAPI, engine: AsyncEngine, hasher: PasswordHasher) -> None:
    clock = SystemClock()
    ids = Uuid7Source(clock)
    tokens = SecretTokens()
    limiter = RateLimiter(SqlUnitOfWorkFactory(engine), clock)
    app.state.idempotency = IdempotencyGate(SqlUnitOfWorkFactory(engine), clock)
    app.state.accounts = Accounts(
        SqlIdentityUnitOfWorkFactory(engine), hasher, tokens, limiter, ids, clock
    )
    app.state.stores = Stores(SqlStoresUnitOfWorkFactory(engine), ids, clock)
    app.state.callers = Callers(SqlCallerUnitOfWorkFactory(engine), clock)
    app.state.memberships = Memberships(
        SqlMembershipUnitOfWorkFactory(engine), tokens, ids, clock, limiter
    )
    app.state.catalog = Catalog(SqlCatalogUnitOfWorkFactory(engine), ids, clock)
    app.state.discovery = Discovery(SqlDiscoveryUnitOfWorkFactory(engine), clock)


def stock_service(
    engine: AsyncEngine, gateway: TigerBeetleGateway, ledger: LedgerSettings
) -> Stock:
    clock = SystemClock()
    ids = Uuid7Source(clock)
    applier = IntentApplier(SqlLedgerUnitOfWorkFactory(engine), gateway, ids, clock)
    backstop = timedelta(seconds=ledger.ledger_backstop_seconds)
    return Stock(SqlInventoryUnitOfWorkFactory(engine), applier, ids, clock, backstop)


def create_app(
    settings: Settings | None = None,
    hasher: PasswordHasher | None = None,
    ledger: LedgerSettings | None = None,
) -> FastAPI:
    resolved = settings or Settings()
    engine = create_engine(database_url(resolved, DbRole.APP))

    @asynccontextmanager
    async def lifespan(started: FastAPI) -> AsyncIterator[None]:
        try:
            resolved_ledger = ledger or LedgerSettings()
            async with open_tigerbeetle(resolved_ledger) as gateway:
                started.state.ledger = gateway
                started.state.readiness_probes["ledger"] = gateway.is_reachable
                started.state.stock = stock_service(engine, gateway, resolved_ledger)
                yield
        finally:
            await engine.dispose()

    exposes_docs = resolved.environment is not Environment.PRODUCTION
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
    attach_services(app, engine, hasher or Argon2idHasher())
    register_error_handlers(app)
    app.add_middleware(OriginCheckMiddleware, allowed_origin=resolved.public_origin)
    app.add_middleware(RequestIdMiddleware)
    if resolved.trusted_proxy_list:
        app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=resolved.trusted_proxy_list)
    app.include_router(platform_router)
    versioned = (
        identity_router,
        stores_router,
        membership_router,
        catalog_router,
        discovery_router,
        inventory_router,
    )
    for router in versioned:
        app.include_router(router, prefix=API_PREFIX)
    return app
