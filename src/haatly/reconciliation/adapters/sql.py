from collections.abc import Sequence
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    Table,
    Text,
    UniqueConstraint,
    select,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from haatly.payouts.public import SqlPayoutsUnitOfWork
from haatly.platform.public import SystemClock, TenantContext, Uuid7Source, module_metadata
from haatly.reconciliation.app.reconciliation import ReconciliationUnitOfWorkFactory
from haatly.reconciliation.domain.model import Mismatch, MismatchKind
from haatly.stores.public import AdminContextDep

metadata = module_metadata("reconciliation")
OPEN = "open"
IDS = Uuid7Source(SystemClock())

exceptions = Table(
    "exceptions",
    metadata,
    Column("id", PgUUID(as_uuid=True), primary_key=True),
    Column("kind", Text, nullable=False),
    Column("reference", Text, nullable=False),
    Column("expected_paise", BigInteger, nullable=False),
    Column("actual_paise", BigInteger, nullable=False),
    Column("details", JSONB, nullable=False),
    Column("status", Text, nullable=False),
    Column("first_seen_at", DateTime(timezone=True), nullable=False),
    Column("last_seen_at", DateTime(timezone=True), nullable=False),
    CheckConstraint("status IN ('open', 'resolved')", name="status_known"),
    UniqueConstraint("kind", "reference"),
)


class SqlExceptionRepository:
    def __init__(self, connection: AsyncConnection) -> None:
        self.connection = connection

    async def record(self, mismatch: Mismatch, now: datetime) -> None:
        statement = insert(exceptions).values(
            id=IDS.new_id(),
            kind=mismatch.kind.value,
            reference=mismatch.reference,
            expected_paise=mismatch.expected_paise,
            actual_paise=mismatch.actual_paise,
            details=mismatch.details,
            status=OPEN,
            first_seen_at=now,
            last_seen_at=now,
        )
        await self.connection.execute(
            statement.on_conflict_do_update(
                index_elements=[exceptions.c.kind, exceptions.c.reference],
                set_={
                    "expected_paise": statement.excluded.expected_paise,
                    "actual_paise": statement.excluded.actual_paise,
                    "details": statement.excluded.details,
                    "status": OPEN,
                    "last_seen_at": now,
                },
            )
        )

    async def resolve_unseen(self, seen: Sequence[tuple[str, str]], now: datetime) -> None:
        statement = update(exceptions).where(exceptions.c.status == OPEN)
        if seen:
            statement = statement.where(
                tuple_(exceptions.c.kind, exceptions.c.reference).not_in(list(seen))
            )
        await self.connection.execute(statement.values(status="resolved", last_seen_at=now))

    async def open(self, limit: int) -> Sequence[Mismatch]:
        rows = await self.connection.execute(
            select(exceptions)
            .where(exceptions.c.status == OPEN)
            .order_by(exceptions.c.first_seen_at, exceptions.c.reference)
            .limit(limit)
        )
        return [
            Mismatch(
                MismatchKind(row.kind),
                row.reference,
                row.expected_paise,
                row.actual_paise,
                dict(row.details),
            )
            for row in rows
        ]


class SqlReconciliationUnitOfWork(SqlPayoutsUnitOfWork):
    @property
    def exceptions(self) -> SqlExceptionRepository:
        return SqlExceptionRepository(self.connection)


class SqlReconciliationUnitOfWorkFactory:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    def __call__(self, context: TenantContext) -> SqlReconciliationUnitOfWork:
        return SqlReconciliationUnitOfWork(self.engine, context)


class ExceptionOut(BaseModel):
    kind: str
    reference: str
    expected_paise: int
    actual_paise: int
    details: dict[str, str]


router = APIRouter(prefix="/admin/reconciliation")


@router.get("/exceptions")
async def open_exceptions(
    request: Request,
    context: AdminContextDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[ExceptionOut]:
    factory: ReconciliationUnitOfWorkFactory = request.app.state.reconciliation_uow
    async with factory(context) as uow:
        found = await uow.exceptions.open(limit)
    return [
        ExceptionOut(
            kind=item.kind.value,
            reference=item.reference,
            expected_paise=item.expected_paise,
            actual_paise=item.actual_paise,
            details=item.details,
        )
        for item in found
    ]
