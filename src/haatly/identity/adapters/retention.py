from datetime import datetime

from sqlalchemy import delete, or_
from sqlalchemy.ext.asyncio import AsyncConnection

from haatly.identity.adapters.tables import sessions
from haatly.identity.domain.model import SessionPolicy


async def prune_sessions(
    connection: AsyncConnection, now: datetime, policy: SessionPolicy | None = None
) -> int:
    rules = policy or SessionPolicy()
    statement = delete(sessions).where(
        or_(
            sessions.c.created_at <= now - rules.absolute,
            sessions.c.last_seen_at <= now - rules.idle,
        )
    )
    return (await connection.execute(statement)).rowcount
