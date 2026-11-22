from datetime import datetime, timedelta

from sqlalchemy import Delete, and_, delete
from sqlalchemy.ext.asyncio import AsyncConnection

from haatly.platform.adapters.tables import (
    idempotency_keys,
    jobs,
    outbox_events,
    processed_events,
    rate_limit_counters,
)

KEEP_COUNTERS = timedelta(days=1)
KEEP_HISTORY = timedelta(days=7)


def statements(now: datetime) -> dict[str, Delete]:
    history = now - KEEP_HISTORY
    return {
        "rate_limit_counters": delete(rate_limit_counters).where(
            rate_limit_counters.c.window_start < now - KEEP_COUNTERS
        ),
        "outbox_events": delete(outbox_events).where(outbox_events.c.published_at < history),
        "processed_events": delete(processed_events).where(
            processed_events.c.processed_at < history
        ),
        "jobs": delete(jobs).where(and_(jobs.c.status == "succeeded", jobs.c.updated_at < history)),
        "idempotency_keys": delete(idempotency_keys).where(
            idempotency_keys.c.completed_at < history
        ),
    }


async def prune_platform(connection: AsyncConnection, now: datetime) -> dict[str, int]:
    removed = {}
    for name, statement in statements(now).items():
        removed[name] = (await connection.execute(statement)).rowcount
    return removed
