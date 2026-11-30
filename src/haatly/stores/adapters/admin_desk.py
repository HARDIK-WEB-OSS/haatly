from collections.abc import Sequence
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from haatly.platform.public import ApiError, SqlUnitOfWork, TenantContext
from haatly.stores.adapters.routes import AdminContextDep
from haatly.stores.app.admin_desk import AdminDesk, AuditRow, NotAnAdminError, UserCard

AUDIT_PAGE_SQL = text("""
SELECT id, occurred_at, actor_role, actor_user_id, action, subject_type, subject_id, details
FROM platform.audit_log
WHERE CAST(:before_at AS timestamptz) IS NULL
    OR (occurred_at, id) < (CAST(:before_at AS timestamptz), CAST(:before_id AS uuid))
ORDER BY occurred_at DESC, id DESC
LIMIT :limit
""")

USER_SQL = text("""
SELECT u.id, u.email, u.is_admin, u.created_at, u.email_verified_at IS NOT NULL AS verified,
    u.deleted_at IS NOT NULL AS deleted, s.id AS store_id, s.name AS store_name
FROM identity.users AS u
LEFT JOIN stores.stores AS s ON s.owner_user_id = u.id
WHERE u.email = :email
LIMIT 1
""")


class SqlAdminReader:
    def __init__(self, connection: AsyncConnection) -> None:
        self.connection = connection

    async def audit_page(
        self, limit: int, before: tuple[datetime, UUID] | None
    ) -> Sequence[AuditRow]:
        params = {
            "limit": limit,
            "before_at": None if before is None else before[0],
            "before_id": None if before is None else before[1],
        }
        rows = await self.connection.execute(AUDIT_PAGE_SQL, params)
        return [AuditRow(*row) for row in rows]

    async def user_by_email(self, email: str) -> UserCard | None:
        row = (await self.connection.execute(USER_SQL, {"email": email})).first()
        return None if row is None else UserCard(*row)


class SqlAdminUnitOfWork(SqlUnitOfWork):
    @property
    def reader(self) -> SqlAdminReader:
        return SqlAdminReader(self.connection)


class SqlAdminUnitOfWorkFactory:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    def __call__(self, context: TenantContext) -> SqlAdminUnitOfWork:
        return SqlAdminUnitOfWork(self.engine, context)


class AuditOut(BaseModel):
    id: UUID
    occurred_at: datetime
    actor_role: str
    actor_user_id: UUID | None
    action: str
    subject_type: str
    subject_id: UUID
    details: dict[str, object]


class UserCardOut(BaseModel):
    id: UUID
    email: str
    is_admin: bool
    created_at: datetime
    email_verified: bool
    deleted: bool
    store_id: UUID | None
    store_name: str | None


def desk_of(request: Request) -> AdminDesk:
    desk: AdminDesk = request.app.state.admin_desk
    return desk


DeskDep = Annotated[AdminDesk, Depends(desk_of)]
router = APIRouter()


@router.get("/admin/audit")
async def audit_log(
    context: AdminContextDep,
    desk: DeskDep,
    before_at: Annotated[datetime | None, Query()] = None,
    before_id: Annotated[UUID | None, Query()] = None,
) -> list[AuditOut]:
    before = None if before_at is None or before_id is None else (before_at, before_id)
    try:
        rows = await desk.audit(context, before)
    except NotAnAdminError as error:
        raise ApiError(status.HTTP_403_FORBIDDEN, "forbidden", "admins only") from error
    return [AuditOut(**vars(row)) for row in rows]


@router.get("/admin/users")
async def find_user(
    email: Annotated[str, Query(min_length=3, max_length=254)],
    context: AdminContextDep,
    desk: DeskDep,
) -> UserCardOut:
    card = await desk.find_user(context, email)
    if card is None:
        raise ApiError(status.HTTP_404_NOT_FOUND, "not_found", "no such user")
    return UserCardOut(**vars(card))
