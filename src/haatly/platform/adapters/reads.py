from collections.abc import Mapping, Sequence
from typing import Any

from fastapi import Request
from sqlalchemy import Row, TextClause
from sqlalchemy.ext.asyncio import AsyncEngine

from haatly.platform.adapters.unit_of_work import SqlUnitOfWork
from haatly.platform.domain.tenancy import TenantContext

type AnyRow = Row[tuple[Any, ...]]


async def read_rows(
    engine: AsyncEngine, context: TenantContext, sql: TextClause, params: Mapping[str, Any]
) -> Sequence[AnyRow]:
    async with SqlUnitOfWork(engine, context) as uow:
        return list(await uow.connection.execute(sql, dict(params)))


async def read_for(
    request: Request, context: TenantContext, sql: TextClause, params: Mapping[str, Any]
) -> Sequence[AnyRow]:
    engine: AsyncEngine = request.app.state.engine
    return await read_rows(engine, context, sql, params)
