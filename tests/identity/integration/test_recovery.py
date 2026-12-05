import json
import re
import smtplib
import ssl
from dataclasses import dataclass, field
from datetime import timedelta
from email.message import EmailMessage as MimeMessage
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy.ext.asyncio import AsyncEngine

from haatly.identity.public import (
    PRIVACY_VERSION,
    Argon2idHasher,
    InvalidTokenError,
    Recovery,
    SecretTokens,
    SqlIdentityUnitOfWorkFactory,
)
from haatly.platform.public import (
    EmailMessage,
    EmailNotSentError,
    EmailProvider,
    EmailSettings,
    FileEmailSender,
    FrozenClock,
    MemoryEmailSender,
    PostmarkEmailSender,
    RateLimiter,
    SmtpEmailSender,
    SqlUnitOfWorkFactory,
    Uuid7Source,
    email_sender,
    postmark_client,
)
from haatly.stores.public import StoreStatus
from tests.payments.conftest import count
from tests.world import PASSWORD, Api, Seeder, unique

pytestmark = pytest.mark.anyio

TOKEN = re.compile(r"token=([A-Za-z0-9_\-]+)")
NEW_PASSWORD = "a-brand-new-passphrase"


def mailbox(api: Api) -> list[EmailMessage]:
    sender: MemoryEmailSender = api.app.state.recovery.sender
    return sender.sent


def token_for(api: Api, email: str, tag: str) -> str:
    message = [m for m in mailbox(api) if m.to == email and m.tag == tag][-1]
    found = TOKEN.search(message.body)
    assert found is not None
    return found.group(1)


async def sign_up(api: Api) -> str:
    email = f"{unique('new')}@example.test"
    body = {"email": email, "password": PASSWORD, "privacy_version": PRIVACY_VERSION}
    assert (await api.call("POST", "/v1/auth/register", json=body)).status_code == 202
    return email


async def log_in(api: Api, email: str, password: str = PASSWORD) -> httpx.Response:
    return await api.call("POST", "/v1/auth/login", json={"email": email, "password": password})


async def test_a_store_needs_a_verified_email_and_a_token_works_once(api: Api) -> None:
    email = await sign_up(api)
    session = (await log_in(api, email)).cookies["haatly_session"]
    store = {"name": "Mine", "slug": unique("mine")}
    early = await api.call("POST", "/v1/stores", token=session, json=store)
    assert early.status_code == 403
    assert early.json()["error"]["code"] == "email_not_verified"
    token = token_for(api, email, "verify")
    assert (await api.call("POST", "/v1/auth/verify", json={"token": token})).status_code == 204
    again = await api.call("POST", "/v1/auth/verify", json={"token": token})
    assert again.status_code == 404
    opened = await api.call("POST", "/v1/stores", token=session, json=store)
    assert opened.status_code == 201, opened.text


async def test_registration_needs_the_current_privacy_notice(api: Api) -> None:
    body = {"email": f"{unique('x')}@example.test", "password": PASSWORD, "privacy_version": "1999"}
    response = await api.call("POST", "/v1/auth/register", json=body)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "consent_required"


async def test_a_reset_changes_the_password_once_and_signs_out_everywhere(api: Api) -> None:
    email = await sign_up(api)
    session = (await log_in(api, email)).cookies["haatly_session"]
    unknown = {"email": f"{unique('ghost')}@example.test"}
    assert (await api.call("POST", "/v1/auth/password-reset", json=unknown)).status_code == 202
    assert not [m for m in mailbox(api) if m.to == unknown["email"]]
    asked = await api.call("POST", "/v1/auth/password-reset", json={"email": email})
    assert asked.status_code == 202
    token = token_for(api, email, "reset")
    weak = {"token": token, "new_password": "short"}
    assert (await api.call("POST", "/v1/auth/password-reset/confirm", json=weak)).status_code == 422
    body = {"token": token, "new_password": NEW_PASSWORD}
    done = await api.call("POST", "/v1/auth/password-reset/confirm", json=body)
    assert done.status_code == 204
    reused = await api.call("POST", "/v1/auth/password-reset/confirm", json=body)
    assert reused.status_code == 404
    assert (await api.call("GET", "/v1/me", token=session)).status_code == 401
    assert (await log_in(api, email)).status_code == 401
    assert (await log_in(api, email, NEW_PASSWORD)).status_code == 200
    bad = await api.call("POST", "/v1/auth/password-reset", json={"email": "not-an-email"})
    assert bad.status_code == 422


async def test_reset_and_verify_tokens_expire(app_engine: AsyncEngine, seeder: Seeder) -> None:
    clock = FrozenClock()
    sender = MemoryEmailSender()
    recovery = Recovery(
        SqlIdentityUnitOfWorkFactory(app_engine),
        Argon2idHasher(),
        SecretTokens(),
        RateLimiter(SqlUnitOfWorkFactory(app_engine), clock),
        sender,
        Uuid7Source(clock),
        clock,
        "https://haatly.test",
    )
    email = f"{unique('late')}@example.test"
    await recovery.register(email, PASSWORD, PRIVACY_VERSION, "10.1.1.1")
    await recovery.request_reset(email, "10.1.1.1")
    verify, reset = (TOKEN.search(m.body) for m in sender.sent)
    assert verify is not None
    assert reset is not None
    clock.advance(timedelta(minutes=31))
    with pytest.raises(InvalidTokenError):
        await recovery.reset(reset.group(1), NEW_PASSWORD)
    clock.advance(timedelta(hours=24))
    with pytest.raises(InvalidTokenError):
        await recovery.verify(verify.group(1))


async def test_deleting_an_account_anonymises_it_and_keeps_the_audit(
    api: Api, seeder: Seeder, app_engine: AsyncEngine
) -> None:
    buyer = await seeder.user("leaving")
    wrong = await api.call(
        "DELETE", "/v1/me", token=buyer.token, json={"password": "not-my-password"}
    )
    assert wrong.status_code == 403
    gone = await api.call("DELETE", "/v1/me", token=buyer.token, json={"password": PASSWORD})
    assert gone.status_code == 204
    assert (await api.call("GET", "/v1/me", token=buyer.token)).status_code == 401
    assert buyer.email is not None
    assert (await log_in(api, buyer.email)).status_code == 401
    anonymised = await count(
        app_engine,
        "SELECT count(*) FROM identity.users WHERE id = :u AND deleted_at IS NOT NULL "
        "AND email LIKE 'deleted-%@deleted.invalid'",
        u=str(buyer.user_id),
    )
    assert anonymised == 1
    audits = await count(
        app_engine,
        "SELECT count(*) FROM platform.audit_log WHERE action = 'identity.account_deleted'",
    )
    assert audits == 1
    owner = await seeder.user("owner")
    await seeder.store(owner, StoreStatus.ACTIVE, published=True)
    refused = await api.call("DELETE", "/v1/me", token=owner.token, json={"password": PASSWORD})
    assert refused.status_code == 409


async def test_email_adapters(tmp_path: Path) -> None:
    message = EmailMessage("a@example.test", "Subject", "Body", "verify")
    files = FileEmailSender(tmp_path / "outbox")
    await files.send(message)
    written = json.loads(next((tmp_path / "outbox").glob("*.json")).read_text(encoding="utf-8"))
    assert written == vars(message)
    seen: list[httpx.Request] = []

    def accept(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ErrorCode": 0, "MessageID": "m-1"})

    settings = EmailSettings(
        _env_file=None,
        email_provider=EmailProvider.POSTMARK,
        postmark_server_token=SecretStr("server-token"),
    )
    postmark = PostmarkEmailSender(
        postmark_client(settings, httpx.MockTransport(accept)), settings.email_from
    )
    await postmark.send(message)
    assert seen[0].url.path == "/email"
    assert seen[0].headers["x-postmark-server-token"] == "server-token"
    assert json.loads(seen[0].content)["To"] == "a@example.test"

    def refuse(_: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"ErrorCode": 300})

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    for handler in (refuse, down):
        failing = PostmarkEmailSender(postmark_client(settings, httpx.MockTransport(handler)), "x")
        with pytest.raises(EmailNotSentError):
            await failing.send(message)


@dataclass
class FakeSmtp:
    calls: list[str] = field(default_factory=list)
    sent: list[MimeMessage] = field(default_factory=list)
    fail_login: bool = False

    def starttls(self, *, context: ssl.SSLContext) -> object:
        self.calls.append("starttls")
        return context

    def login(self, user: str, password: str) -> object:
        self.calls.append(f"login {user} {len(password)}")
        if self.fail_login:
            raise smtplib.SMTPAuthenticationError(535, b"no")
        return None

    def send_message(self, msg: MimeMessage) -> object:
        self.sent.append(msg)
        return None

    def quit(self) -> object:
        self.calls.append("quit")
        return None


SMTP_SETTINGS: dict[str, object] = {
    "email_provider": EmailProvider.SMTP,
    "smtp_host": "smtp.example.test",
    "smtp_username": "no-reply@example.test",
    "smtp_password": SecretStr("secret-pass"),
    "email_from": "Haatly <no-reply@example.test>",
}


def smtp_settings(**overrides: object) -> EmailSettings:
    return EmailSettings.model_validate(SMTP_SETTINGS | overrides)


async def test_smtp_sends_over_starttls_and_always_quits() -> None:
    settings = smtp_settings()
    server = FakeSmtp()
    opened: list[tuple[str, int]] = []

    def connect(host: str, port: int) -> FakeSmtp:
        opened.append((host, port))
        return server

    message = EmailMessage("a@example.test", "Hi", "Body", "verify")
    await SmtpEmailSender(settings, connect).send(message)
    assert opened == [("smtp.example.test", 587)]
    assert server.calls == ["starttls", "login no-reply@example.test 11", "quit"]
    assert server.sent[0]["To"] == "a@example.test"
    assert server.sent[0]["From"] == "Haatly <no-reply@example.test>"
    assert server.sent[0].get_content().strip() == "Body"
    refusing = FakeSmtp(fail_login=True)
    with pytest.raises(EmailNotSentError):
        await SmtpEmailSender(settings, lambda _h, _p: refusing).send(message)
    assert refusing.calls[-1] == "quit"

    def unreachable(_host: str, _port: int) -> FakeSmtp:
        raise ConnectionRefusedError

    with pytest.raises(EmailNotSentError):
        await SmtpEmailSender(settings, unreachable).send(message)


async def test_smtp_settings_guard_production() -> None:
    assert isinstance(email_sender(smtp_settings()), SmtpEmailSender)
    for environment in ("staging", "production"):
        smtp_settings(environment=environment)
        for missing in ("smtp_host", "smtp_username"):
            with pytest.raises(ValidationError):
                smtp_settings(environment=environment, **{missing: ""})
        with pytest.raises(ValidationError):
            smtp_settings(environment=environment, smtp_password=SecretStr(""))
        smtp_settings(environment=environment, smtp_username="No-Reply@Example.test")
        with pytest.raises(ValidationError, match="fails DKIM"):
            smtp_settings(environment=environment, smtp_username="someone@gmail.com")
    smtp_settings(smtp_username="someone@gmail.com")


async def test_email_settings_choose_the_adapter_and_guard_production() -> None:
    assert isinstance(
        email_sender(EmailSettings(_env_file=None, email_provider=EmailProvider.MEMORY)),
        MemoryEmailSender,
    )
    assert isinstance(email_sender(EmailSettings(_env_file=None)), FileEmailSender)
    postmark = EmailSettings(_env_file=None, email_provider=EmailProvider.POSTMARK)
    assert isinstance(email_sender(postmark), PostmarkEmailSender)
    for provider in (EmailProvider.FILE, EmailProvider.POSTMARK):
        with pytest.raises(ValidationError):
            EmailSettings(_env_file=None, environment="production", email_provider=provider)
    EmailSettings(
        _env_file=None,
        environment="production",
        email_provider=EmailProvider.POSTMARK,
        postmark_server_token=SecretStr("t"),
    )


async def test_the_privacy_and_account_pages(api: Api) -> None:
    privacy = await api.call("GET", "/privacy")
    assert privacy.status_code == 200
    assert PRIVACY_VERSION in privacy.text
    assert "frame-ancestors 'none'" in privacy.headers["content-security-policy"]
    terms = await api.call("GET", "/terms")
    assert terms.status_code == 200
    for page in (privacy, terms):
        assert 'href="mailto:support@localhost"' in page.text
        assert "the Haatly team" in page.text
    for action in ("verify", "reset"):
        page = await api.call("GET", f"/account/{action}?token=abc")
        assert page.status_code == 200
        assert 'name="token" value="abc"' in page.text
    deletion = await api.call("GET", "/account/delete")
    assert (deletion.status_code, deletion.headers["location"]) == (
        303,
        "/login?next=%2Faccount%2Fdelete",
    )
    script = await api.call("GET", "/static/app.js")
    assert script.status_code == 200
    assert "javascript" in script.headers["content-type"]
