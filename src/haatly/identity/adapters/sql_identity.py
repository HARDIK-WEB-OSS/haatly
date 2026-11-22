from collections.abc import Mapping, Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import ColumnElement, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from haatly.identity.adapters.tables import email_tokens, sessions, users
from haatly.identity.app.ports import EmailTakenError
from haatly.identity.domain.model import EmailToken, Session, SessionHolder, TokenPurpose, User
from haatly.platform.public import is_unique_violation

USER_COLUMNS = (
    users.c.id,
    users.c.email,
    users.c.password_hash,
    users.c.is_admin,
    users.c.created_at,
    users.c.email_verified_at,
    users.c.consent_version,
    users.c.consent_at,
)


class SqlUserRepository:
    def __init__(self, connection: AsyncConnection) -> None:
        self.connection = connection

    async def add(self, user: User) -> None:
        statement = insert(users).values(
            id=user.id,
            email=user.email,
            password_hash=user.password_hash,
            is_admin=user.is_admin,
            created_at=user.created_at,
            updated_at=user.created_at,
            email_verified_at=user.email_verified_at,
            consent_version=user.consent_version,
            consent_at=user.consent_at,
        )
        try:
            async with self.connection.begin_nested():
                await self.connection.execute(statement)
        except IntegrityError as error:
            if is_unique_violation(error):
                raise EmailTakenError from error
            raise

    async def find(self, *conditions: ColumnElement[bool]) -> User | None:
        row = (await self.connection.execute(select(*USER_COLUMNS).where(*conditions))).first()
        return None if row is None else User(*row)

    async def get(self, user_id: UUID) -> User | None:
        return await self.find(users.c.id == user_id)

    async def by_email(self, email: str) -> User | None:
        return await self.find(users.c.email == email)

    async def set_password_hash(self, user_id: UUID, password_hash: str, now: datetime) -> None:
        await self.connection.execute(
            update(users)
            .where(users.c.id == user_id)
            .values(password_hash=password_hash, updated_at=now)
        )

    async def mark_verified(self, user_id: UUID, now: datetime) -> None:
        await self.connection.execute(
            update(users)
            .where(users.c.id == user_id, users.c.email_verified_at.is_(None))
            .values(email_verified_at=now, updated_at=now)
        )

    async def anonymise(self, user_id: UUID, replacement_hash: str, now: datetime) -> bool:
        changed = await self.connection.scalar(
            select(func.identity.anonymise_user(user_id, replacement_hash, now))
        )
        return bool(changed)

    async def set_admin(self, user_id: UUID, now: datetime) -> None:
        await self.connection.execute(
            update(users).where(users.c.id == user_id).values(is_admin=True, updated_at=now)
        )

    async def emails(self, user_ids: Sequence[UUID]) -> Mapping[UUID, str]:
        statement = select(users.c.id, users.c.email).where(users.c.id.in_(user_ids))
        return {row.id: row.email for row in await self.connection.execute(statement)}


class SqlSessionRepository:
    def __init__(self, connection: AsyncConnection) -> None:
        self.connection = connection

    async def add(self, session: Session) -> None:
        await self.connection.execute(
            insert(sessions).values(
                id=session.id,
                user_id=session.user_id,
                token_hash=session.token_hash,
                created_at=session.created_at,
                last_seen_at=session.last_seen_at,
            )
        )

    async def with_user(self, token_hash: str) -> SessionHolder | None:
        statement = (
            select(
                sessions.c.id,
                sessions.c.user_id,
                sessions.c.token_hash,
                sessions.c.created_at,
                sessions.c.last_seen_at,
                users.c.is_admin,
            )
            .join(users, users.c.id == sessions.c.user_id)
            .where(sessions.c.token_hash == token_hash)
        )
        row = (await self.connection.execute(statement)).first()
        if row is None:
            return None
        return SessionHolder(Session(*row[:5]), row.is_admin)

    async def touch(self, session_id: UUID, now: datetime) -> None:
        await self.connection.execute(
            update(sessions).where(sessions.c.id == session_id).values(last_seen_at=now)
        )

    async def delete(self, token_hash: str) -> None:
        await self.connection.execute(delete(sessions).where(sessions.c.token_hash == token_hash))

    async def delete_for_user(self, user_id: UUID) -> None:
        await self.connection.execute(delete(sessions).where(sessions.c.user_id == user_id))


class SqlEmailTokenRepository:
    def __init__(self, connection: AsyncConnection) -> None:
        self.connection = connection

    async def add(self, token: EmailToken) -> None:
        await self.connection.execute(
            insert(email_tokens).values(
                id=token.id,
                user_id=token.user_id,
                purpose=token.purpose.value,
                token_hash=token.token_hash,
                expires_at=token.expires_at,
                created_at=token.created_at,
            )
        )

    async def claim(self, token_hash: str, purpose: TokenPurpose, now: datetime) -> UUID | None:
        statement = (
            update(email_tokens)
            .where(
                email_tokens.c.token_hash == token_hash,
                email_tokens.c.purpose == purpose.value,
                email_tokens.c.used_at.is_(None),
                email_tokens.c.expires_at > now,
            )
            .values(used_at=now)
            .returning(email_tokens.c.user_id)
        )
        user_id = (await self.connection.execute(statement)).scalar_one_or_none()
        return None if user_id is None else UUID(str(user_id))

    async def retire(self, user_id: UUID, purpose: TokenPurpose, now: datetime) -> None:
        await self.connection.execute(
            update(email_tokens)
            .where(
                email_tokens.c.user_id == user_id,
                email_tokens.c.purpose == purpose.value,
                email_tokens.c.used_at.is_(None),
            )
            .values(used_at=now)
        )
