from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request, status
from pydantic import BaseModel

from haatly.payments.app.ports import PaymentsUnitOfWorkFactory
from haatly.platform.public import (
    ApiError,
    AuditAction,
    SystemClock,
    Uuid7Source,
    list_dead_jobs,
    record_audit,
    retry_dead_job,
)
from haatly.stores.public import AdminContextDep


class DeadJobOut(BaseModel):
    id: UUID
    kind: str
    attempts: int
    last_error: str | None
    updated_at: datetime


class DeadWebhookOut(BaseModel):
    id: UUID
    event_key: str
    event_type: str | None
    error: str | None
    received_at: datetime


def payments_uow_of(request: Request) -> PaymentsUnitOfWorkFactory:
    factory: PaymentsUnitOfWorkFactory = request.app.state.payments_uow
    return factory


router = APIRouter(prefix="/admin")
Limit = Annotated[int, Query(ge=1, le=100)]


@router.get("/jobs/dead")
async def dead_jobs(
    request: Request, context: AdminContextDep, limit: Limit = 50
) -> list[DeadJobOut]:
    found = await list_dead_jobs(payments_uow_of(request), context, limit)
    return [
        DeadJobOut(
            id=job.id,
            kind=job.kind,
            attempts=job.attempts,
            last_error=job.last_error,
            updated_at=job.updated_at,
        )
        for job in found
    ]


@router.post("/jobs/{job_id}/retry", status_code=status.HTTP_202_ACCEPTED)
async def retry_job(request: Request, job_id: UUID, context: AdminContextDep) -> dict[str, str]:
    clock = SystemClock()
    async with payments_uow_of(request)(context) as uow:
        revived = await retry_dead_job(uow, clock, job_id)
        if not revived:
            raise ApiError(status.HTTP_404_NOT_FOUND, "not_found", "no such dead job")
        await record_audit(
            uow, Uuid7Source(clock), clock, AuditAction("platform.job_retried", "job", job_id)
        )
    return {"status": "queued"}


@router.get("/webhooks/dead-lettered")
async def dead_webhooks(
    request: Request, context: AdminContextDep, limit: Limit = 50
) -> list[DeadWebhookOut]:
    async with payments_uow_of(request)(context) as uow:
        found = await uow.inbox.dead_lettered(limit)
    return [
        DeadWebhookOut(
            id=entry.id,
            event_key=entry.event_key,
            event_type=entry.event_type,
            error=entry.error,
            received_at=entry.received_at,
        )
        for entry in found
    ]
