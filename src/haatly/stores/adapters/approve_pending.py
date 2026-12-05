import asyncio
import sys
from collections.abc import Sequence

from haatly.platform.public import (
    DbRole,
    Settings,
    SystemClock,
    Uuid7Source,
    create_engine,
    database_url,
)
from haatly.stores.adapters.unit_of_work import SqlStoresUnitOfWorkFactory
from haatly.stores.app.stores import Stores
from haatly.stores.domain.model import Store


async def approve_pending(settings: Settings) -> list[Store]:
    engine = create_engine(database_url(settings, DbRole.OPS), pool_size=1)
    clock = SystemClock()
    try:
        stores = Stores(SqlStoresUnitOfWorkFactory(engine), Uuid7Source(clock), clock)
        details = {"via": "approve-pending", "database_role": DbRole.OPS.value}
        return await stores.approve_pending(details)
    finally:
        await engine.dispose()


def main(argv: Sequence[str] | None = None, settings: Settings | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments:
        sys.stderr.write("usage: approve_pending\n")
        return 2
    approved = asyncio.run(approve_pending(settings or Settings()))
    for store in approved:
        sys.stdout.write(f"approved {store.slug} ({store.id})\n")
    sys.stdout.write(f"{len(approved)} pending stores approved\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
