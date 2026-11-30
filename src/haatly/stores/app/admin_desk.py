from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, Self
from uuid import UUID

from haatly.platform.kernel import (
    ActorRole,
    AuditAction,
    Clock,
    IdSource,
    TenantContext,
    UnitOfWork,
    record_audit,
)

AUDIT_PAGE = 50
USER_LOOKED_UP = "identity.user_looked_up"


class NotAnAdminError(PermissionError):
    pass


@dataclass(frozen=True)
class AuditRow:
    id: UUID
    occurred_at: datetime
    actor_role: str
    actor_user_id: UUID | None
    action: str
    subject_type: str
    subject_id: UUID
    details: dict[str, object]


@dataclass(frozen=True)
class UserCard:
    id: UUID
    email: str
    is_admin: bool
    created_at: datetime
    email_verified: bool
    deleted: bool
    store_id: UUID | None
    store_name: str | None


class AdminReader(Protocol):
    async def audit_page(
        self, limit: int, before: tuple[datetime, UUID] | None
    ) -> Sequence[AuditRow]: ...

    async def user_by_email(self, email: str) -> UserCard | None: ...


class AdminUnitOfWork(UnitOfWork, Protocol):
    @property
    def reader(self) -> AdminReader: ...

    async def __aenter__(self) -> Self: ...


class AdminUnitOfWorkFactory(Protocol):
    def __call__(self, context: TenantContext) -> AdminUnitOfWork: ...


def admin_only(context: TenantContext) -> None:
    if context.role is not ActorRole.ADMIN:
        raise NotAnAdminError


@dataclass
class AdminDesk:
    uow_factory: AdminUnitOfWorkFactory
    ids: IdSource
    clock: Clock

    async def audit(
        self, context: TenantContext, before: tuple[datetime, UUID] | None
    ) -> list[AuditRow]:
        admin_only(context)
        async with self.uow_factory(context) as uow:
            return list(await uow.reader.audit_page(AUDIT_PAGE, before))

    async def find_user(self, context: TenantContext, email: str) -> UserCard | None:
        admin_only(context)
        wanted = email.strip().lower()
        async with self.uow_factory(context) as uow:
            card = await uow.reader.user_by_email(wanted)
            if card is not None:
                what = AuditAction(USER_LOOKED_UP, "user", card.id, {})
                await record_audit(uow, self.ids, self.clock, what)
        return card
