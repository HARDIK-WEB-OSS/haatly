import asyncio

from alembic import context
from sqlalchemy import URL, Connection, MetaData

from haatly.catalog.public import catalog_metadata
from haatly.discovery.public import discovery_metadata
from haatly.identity.public import identity_metadata
from haatly.inventory.public import inventory_metadata
from haatly.ledger.public import ledger_metadata
from haatly.membership.public import membership_metadata
from haatly.ordering.public import ordering_metadata
from haatly.payments.public import payments_metadata
from haatly.payouts.public import payouts_metadata
from haatly.platform.public import DbRole, Settings, create_engine, database_url, platform_metadata
from haatly.reconciliation.public import reconciliation_metadata
from haatly.shopping.public import shopping_metadata
from haatly.stores.public import stores_metadata

MODULE_METADATA: tuple[MetaData, ...] = (
    platform_metadata,
    ledger_metadata,
    identity_metadata,
    stores_metadata,
    membership_metadata,
    catalog_metadata,
    discovery_metadata,
    inventory_metadata,
    ordering_metadata,
    payments_metadata,
    payouts_metadata,
    reconciliation_metadata,
    shopping_metadata,
)
MANAGED_SCHEMAS = frozenset(metadata.schema for metadata in MODULE_METADATA)
VERSION_TABLE_SCHEMA = "public"


class OfflineMigrationsUnsupportedError(RuntimeError):
    pass


def include_name(name: str | None, type_: str, _parents: object) -> bool:
    if type_ == "schema":
        return name in MANAGED_SCHEMAS
    return True


def configure_and_run(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=list(MODULE_METADATA),
        include_schemas=True,
        include_name=include_name,
        version_table_schema=VERSION_TABLE_SCHEMA,
        compare_type=True,
        compare_server_default=True,
        transaction_per_migration=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def migration_url() -> URL:
    configured = context.config.attributes.get("url")
    if isinstance(configured, URL):
        return configured
    return database_url(Settings(), DbRole.OWNER)


async def run_online() -> None:
    engine = create_engine(migration_url(), pool_size=1)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(configure_and_run)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    raise OfflineMigrationsUnsupportedError
asyncio.run(run_online())
