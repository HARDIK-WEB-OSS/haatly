import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from haatly.identity.app.ports import (
    EmailTakenError,
    IdentityUnitOfWork,
    IdentityUnitOfWorkFactory,
    PasswordHasher,
    TokenSource,
)
from haatly.identity.domain.model import (
    PRIVACY_VERSION,
    RESET_LIFETIME,
    VERIFY_LIFETIME,
    EmailToken,
    TokenPurpose,
    User,
    check_password,
    normalize_email,
)
from haatly.platform.kernel import (
    SYSTEM,
    ActorRole,
    AuditAction,
    Clock,
    EmailMessage,
    EmailSender,
    IdSource,
    RateLimiter,
    RateLimitRule,
    TenantContext,
    hash_token,
    record_audit,
)

logger = logging.getLogger("haatly.identity")
HOUR = timedelta(hours=1)
REGISTER_PER_IP = RateLimitRule("register.ip", 10, HOUR)
RESET_PER_IP = RateLimitRule("reset.ip", 10, HOUR)
RESET_PER_EMAIL = RateLimitRule("reset.email", 5, HOUR)
VERIFY_RESEND_PER_USER = RateLimitRule("verify.resend", 5, HOUR)


class ConsentRequiredError(ValueError):
    pass


class InvalidTokenError(LookupError):
    pass


class WrongPasswordError(PermissionError):
    pass


@dataclass
class Recovery:
    uow_factory: IdentityUnitOfWorkFactory
    hasher: PasswordHasher
    tokens: TokenSource
    limiter: RateLimiter
    sender: EmailSender
    ids: IdSource
    clock: Clock
    origin: str

    async def deliver(self, message: EmailMessage) -> None:
        try:
            await self.sender.send(message)
        except Exception:  # noqa: BLE001
            logger.warning("email not sent", extra={"tag": message.tag})

    async def issue(
        self, uow: IdentityUnitOfWork, user_id: UUID, purpose: TokenPurpose, now: datetime
    ) -> str:
        token = self.tokens.new_token()
        lifetime = VERIFY_LIFETIME if purpose is TokenPurpose.VERIFY else RESET_LIFETIME
        await uow.email_tokens.retire(user_id, purpose, now)
        await uow.email_tokens.add(
            EmailToken(self.ids.new_id(), user_id, purpose, hash_token(token), now + lifetime, now)
        )
        return token

    async def register(
        self, raw_email: str, password: str, privacy_version: str, client_ip: str
    ) -> None:
        await self.limiter.enforce(REGISTER_PER_IP, client_ip)
        email = normalize_email(raw_email)
        if privacy_version != PRIVACY_VERSION:
            raise ConsentRequiredError
        password_hash = await self.hasher.hash(check_password(password))
        now = self.clock.now()
        user = User(self.ids.new_id(), email, password_hash, False, now, None, privacy_version, now)
        async with self.uow_factory(SYSTEM) as uow:
            message = await self.welcome(uow, user, now)
        await self.deliver(message)

    async def welcome(self, uow: IdentityUnitOfWork, user: User, now: datetime) -> EmailMessage:
        try:
            await uow.users.add(user)
        except EmailTakenError:
            return already_registered(user.email, self.origin)
        token = await self.issue(uow, user.id, TokenPurpose.VERIFY, now)
        return verification(user.email, self.origin, token)

    async def verify(self, token: str) -> None:
        now = self.clock.now()
        async with self.uow_factory(SYSTEM) as uow:
            user_id = await uow.email_tokens.claim(hash_token(token), TokenPurpose.VERIFY, now)
            if user_id is None:
                raise InvalidTokenError
            await uow.users.mark_verified(user_id, now)

    async def request_reset(self, raw_email: str, client_ip: str) -> None:
        email = normalize_email(raw_email)
        await self.limiter.enforce(RESET_PER_IP, client_ip)
        await self.limiter.enforce(RESET_PER_EMAIL, email)
        now = self.clock.now()
        async with self.uow_factory(SYSTEM) as uow:
            user = await uow.users.by_email(email)
            if user is None:
                return
            token = await self.issue(uow, user.id, TokenPurpose.RESET, now)
        await self.deliver(reset_message(email, self.origin, token))

    async def reset(self, token: str, new_password: str) -> None:
        password_hash = await self.hasher.hash(check_password(new_password))
        now = self.clock.now()
        async with self.uow_factory(SYSTEM) as uow:
            user_id = await uow.email_tokens.claim(hash_token(token), TokenPurpose.RESET, now)
            if user_id is None:
                raise InvalidTokenError
            await uow.users.set_password_hash(user_id, password_hash, now)
            await uow.sessions.delete_for_user(user_id)

    async def resend_verification(self, user_id: UUID) -> None:
        await self.limiter.enforce(VERIFY_RESEND_PER_USER, str(user_id))
        now = self.clock.now()
        async with self.uow_factory(SYSTEM) as uow:
            user = await uow.users.get(user_id)
            if user is None or user.email_verified_at is not None:
                return
            token = await self.issue(uow, user.id, TokenPurpose.VERIFY, now)
        await self.deliver(verification(user.email, self.origin, token))

    async def is_verified(self, user_id: UUID) -> bool:
        async with self.uow_factory(SYSTEM) as uow:
            user = await uow.users.get(user_id)
        return user is not None and user.email_verified_at is not None

    async def delete_account(self, user_id: UUID, password: str) -> None:
        async with self.uow_factory(SYSTEM) as uow:
            user = await uow.users.get(user_id)
        if user is None or not await self.hasher.verify(user.password_hash, password):
            raise WrongPasswordError
        replacement = await self.hasher.hash(self.tokens.new_token())
        context = TenantContext(ActorRole.BUYER, user_id)
        async with self.uow_factory(context) as uow:
            await uow.users.anonymise(user_id, replacement, self.clock.now())
            what = AuditAction("identity.account_deleted", "user", user_id)
            await record_audit(uow, self.ids, self.clock, what)


def verification(email: str, origin: str, token: str) -> EmailMessage:
    body = (
        "Welcome to Haatly.\n\n"
        f"Confirm your email address: {origin}/account/verify?token={token}\n\n"
        "The link works once and expires in 24 hours. If you did not sign up, ignore this email."
    )
    return EmailMessage(email, "Confirm your email for Haatly", body, "verify")


def already_registered(email: str, origin: str) -> EmailMessage:
    body = (
        "Someone tried to create a Haatly account with this email address, "
        "but you already have one.\n\n"
        f"If you forgot your password, reset it here: {origin}/account/reset\n\n"
        "If it was not you, no action is needed."
    )
    return EmailMessage(email, "You already have a Haatly account", body, "already_registered")


def reset_message(email: str, origin: str, token: str) -> EmailMessage:
    body = (
        f"Reset your Haatly password: {origin}/account/reset?token={token}\n\n"
        "The link works once and expires in 30 minutes. Resetting signs you out everywhere.\n"
        "If you did not ask for this, ignore this email."
    )
    return EmailMessage(email, "Reset your Haatly password", body, "reset")
