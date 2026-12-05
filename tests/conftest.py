from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
from alembic import command
from alembic.config import Config
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine
from testcontainers.core.container import DockerContainer
from testcontainers.core.wait_strategies import ExecWaitStrategy, LogMessageWaitStrategy

from haatly.identity.public import Argon2idHasher
from haatly.ledger.public import LedgerSettings
from haatly.main import Adapters, create_app
from haatly.payments.public import FakeRazorpay, PaymentSettings, ProviderKind
from haatly.platform.public import (
    DbRole,
    Environment,
    MemoryEmailSender,
    MemoryObjectStore,
    Settings,
    SqlUnitOfWorkFactory,
    StoreApproval,
    create_engine,
    database_url,
)
from tests.world import PASSWORD, Api, Seeder

REPO_ROOT = Path(__file__).resolve().parents[1]
POSTGRES_IMAGE = "postgis/postgis:16-3.5"
ROLES_SCRIPT = REPO_ROOT / "docker" / "postgres" / "initdb" / "01-roles.sql"
TIGERBEETLE_IMAGE = "ghcr.io/tigerbeetle/tigerbeetle:0.17.9"
START_SCRIPT = REPO_ROOT / "docker" / "tigerbeetle" / "start-tigerbeetle.sh"
SECCOMP_PROFILE = REPO_ROOT / "docker" / "seccomp" / "io-uring.json"
CONTAINER_SCRIPT = "/opt/haatly/start-tigerbeetle.sh"
TEST_DATABASE = "haatly_test"
TEST_PASSWORDS = {
    "POSTGRES_PASSWORD": "test-superuser",
    "HAATLY_DB_OWNER_PASSWORD": "test-owner",
    "HAATLY_DB_APP_PASSWORD": "test-app",
    "HAATLY_DB_OPS_PASSWORD": "test-ops",
}
TEST_WEBHOOK_SECRET = "whsec_test_0123456789"
TRUNCATED_TABLES = (
    "shopping.cart_lines",
    "shopping.wishlist_items",
    "shopping.addresses",
    "reconciliation.exceptions",
    "payouts.payout_items",
    "payouts.payouts",
    "payments.webhook_inbox",
    "payments.settlements",
    "payments.refunds",
    "payments.returns",
    "payments.payments",
    "ordering.order_events",
    "ordering.order_lines",
    "ordering.orders",
    "inventory.stock_levels",
    "inventory.movement_lines",
    "inventory.movements",
    "discovery.store_locations",
    "discovery.pin_codes",
    "discovery.pin_imports",
    "catalog.product_images",
    "catalog.product_search",
    "catalog.variant_prices",
    "catalog.variants",
    "catalog.products",
    "platform.jobs",
    "platform.outbox_events",
    "platform.processed_events",
    "platform.idempotency_keys",
    "ledger.transfers",
    "ledger.intent_accounts",
    "ledger.intents",
    "ledger.accounts",
    "ledger.drift",
    "ledger.cursors",
    "membership.invitations",
    "membership.memberships",
    "stores.stores",
    "identity.email_tokens",
    "identity.sessions",
    "identity.users",
    "platform.audit_log",
    "platform.rate_limit_counters",
)


@pytest.fixture(scope="session")
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="session")
def postgres_container() -> Iterator[DockerContainer]:
    container = (
        DockerContainer(POSTGRES_IMAGE)
        .with_env("POSTGRES_DB", TEST_DATABASE)
        .with_envs(**TEST_PASSWORDS)
        .with_exposed_ports(5432)
        .with_volume_mapping(str(ROLES_SCRIPT), "/docker-entrypoint-initdb.d/20-haatly-roles.sql")
        .waiting_for(ExecWaitStrategy(["pg_isready", "-h", "127.0.0.1", "-U", "postgres"]))
    )
    with container:
        yield container


def loopback(host: str) -> str:
    return "127.0.0.1" if host == "localhost" else host


@pytest.fixture(scope="session")
def settings(postgres_container: DockerContainer) -> Settings:
    return Settings(
        environment=Environment.TEST,
        db_host=loopback(postgres_container.get_container_host_ip()),
        db_port=int(postgres_container.get_exposed_port(5432)),
        db_name=TEST_DATABASE,
        db_owner_password=SecretStr(TEST_PASSWORDS["HAATLY_DB_OWNER_PASSWORD"]),
        db_app_password=SecretStr(TEST_PASSWORDS["HAATLY_DB_APP_PASSWORD"]),
        db_ops_password=SecretStr(TEST_PASSWORDS["HAATLY_DB_OPS_PASSWORD"]),
        feature_checkout=True,
        store_approval=StoreApproval.MANUAL,
    )


def alembic_config(settings: Settings) -> Config:
    config = Config(toml_file=REPO_ROOT / "pyproject.toml")
    config.attributes["url"] = database_url(settings, DbRole.OWNER)
    return config


@pytest.fixture(scope="session")
def migrated(settings: Settings) -> Settings:
    command.upgrade(alembic_config(settings), "head")
    return settings


LOCK_HOLDERS = text(
    "SELECT usename, state, left(query, 120) FROM pg_stat_activity "
    "WHERE datname = current_database() AND pid <> pg_backend_pid() AND state <> 'idle'"
)


class TruncationBlockedError(AssertionError):
    pass


async def truncate_everything(settings: Settings) -> None:
    engine = create_engine(database_url(settings, DbRole.OWNER), pool_size=2)
    try:
        async with engine.begin() as connection:
            await connection.execute(text("SET LOCAL lock_timeout = '5s'"))
            await connection.execute(text(f"TRUNCATE {', '.join(TRUNCATED_TABLES)}"))
    except DBAPIError as error:
        async with engine.connect() as connection:
            holders = (await connection.execute(LOCK_HOLDERS)).all()
        raise TruncationBlockedError(f"sessions left open by the test: {holders}") from error
    finally:
        await engine.dispose()


@pytest.fixture
async def app_engine(migrated: Settings) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(database_url(migrated, DbRole.APP), pool_size=20)
    yield engine
    await engine.dispose()
    await truncate_everything(migrated)


@pytest.fixture(scope="session")
def password_hash() -> str:
    return Argon2idHasher().hasher.hash(PASSWORD)


@pytest.fixture
def seeder(app_engine: AsyncEngine, password_hash: str) -> Seeder:
    return Seeder(app_engine, password_hash)


@pytest.fixture(scope="session")
def payment_settings() -> PaymentSettings:
    return PaymentSettings(
        environment="test",
        payments_provider=ProviderKind.FAKE,
        razorpay_webhook_secret=SecretStr(TEST_WEBHOOK_SECRET),
        order_hold_seconds=600,
    )


@pytest.fixture
async def api(
    migrated: Settings,
    app_engine: AsyncEngine,
    ledger_settings: LedgerSettings,
    payment_settings: PaymentSettings,
) -> AsyncIterator[Api]:
    app = create_app(
        migrated,
        ledger=ledger_settings,
        payments=payment_settings,
        adapters=Adapters(
            provider=FakeRazorpay(), email=MemoryEmailSender(), objects=MemoryObjectStore()
        ),
    )
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="https://testserver") as client,
    ):
        yield Api(client, migrated.public_origin, app)


@pytest.fixture
def uow_factory(app_engine: AsyncEngine) -> SqlUnitOfWorkFactory:
    return SqlUnitOfWorkFactory(app_engine)


@pytest.fixture(scope="session")
def tigerbeetle_container() -> Iterator[DockerContainer]:
    container = (
        DockerContainer(TIGERBEETLE_IMAGE)
        .with_exposed_ports(3000)
        .with_volume_mapping(str(START_SCRIPT), CONTAINER_SCRIPT)
        .with_kwargs(
            entrypoint=["/bin/sh", CONTAINER_SCRIPT],
            security_opt=[f"seccomp={SECCOMP_PROFILE.read_text(encoding='utf-8')}"],
        )
        .waiting_for(LogMessageWaitStrategy("listening on"))
    )
    with container:
        yield container


@pytest.fixture(scope="session")
def ledger_settings(tigerbeetle_container: DockerContainer) -> LedgerSettings:
    host = tigerbeetle_container.get_container_host_ip()
    port = tigerbeetle_container.get_exposed_port(3000)
    return LedgerSettings(tigerbeetle_addresses=f"{host}:{port}", tigerbeetle_timeout_seconds=10)
