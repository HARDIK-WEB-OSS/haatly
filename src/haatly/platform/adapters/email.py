import asyncio
import json
import smtplib
import ssl
from collections.abc import Callable
from dataclasses import dataclass, field
from email.message import EmailMessage as MimeMessage
from email.utils import parseaddr
from enum import StrEnum
from pathlib import Path
from typing import Protocol, Self

import httpx
from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from haatly.platform.domain.email import EmailMessage, EmailSender


class EmailNotSentError(RuntimeError):
    pass


class EmailProvider(StrEnum):
    MEMORY = "memory"
    FILE = "file"
    POSTMARK = "postmark"
    SMTP = "smtp"


class InsecureEmailSettingsError(ValueError):
    pass


PRODUCTION_LIKE = frozenset({"staging", "production"})


class EmailSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="HAATLY_", env_file=".env", extra="ignore", hide_input_in_errors=True
    )

    environment: str = "development"
    email_provider: EmailProvider = EmailProvider.FILE
    email_from: str = "Haatly <no-reply@localhost>"
    email_outbox_dir: str = "build/email-outbox"
    postmark_server_token: SecretStr = SecretStr("")
    postmark_base_url: str = "https://api.postmarkapp.com"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")

    @model_validator(mode="after")
    def refuse_local_email_in_production(self) -> Self:
        if self.environment not in PRODUCTION_LIKE:
            return self
        if self.email_provider is EmailProvider.POSTMARK:
            if not self.postmark_server_token.get_secret_value():
                raise InsecureEmailSettingsError("production needs HAATLY_POSTMARK_SERVER_TOKEN")
            return self
        if self.email_provider is EmailProvider.SMTP:
            self.require_smtp()
            return self
        raise InsecureEmailSettingsError("production must send real email")

    def require_smtp(self) -> None:
        if not (self.smtp_host and self.smtp_username and self.smtp_password.get_secret_value()):
            raise InsecureEmailSettingsError(
                "production needs HAATLY_SMTP_HOST, HAATLY_SMTP_USERNAME and HAATLY_SMTP_PASSWORD"
            )
        sender = parseaddr(self.email_from)[1].strip().lower()
        if sender != self.smtp_username.strip().lower():
            raise InsecureEmailSettingsError(
                f"HAATLY_EMAIL_FROM address {sender or '(none)'} differs from "
                f"HAATLY_SMTP_USERNAME {self.smtp_username}: Gmail rewrites or rejects mail sent "
                "from an address it did not sign for, so it fails DKIM and lands in spam. "
                "Send from the SMTP account's own address, written as Name <address>."
            )


@dataclass
class MemoryEmailSender:
    sent: list[EmailMessage] = field(default_factory=list)

    async def send(self, message: EmailMessage) -> None:
        self.sent.append(message)


@dataclass
class FileEmailSender:
    directory: Path

    async def send(self, message: EmailMessage) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        number = len(list(self.directory.glob("*.json"))) + 1
        target = self.directory / f"{number:06d}-{message.tag}.json"
        content = json.dumps(vars(message), indent=2)
        target.write_text(content, encoding="utf-8", newline="\n")


class PostmarkEmailSender:
    def __init__(self, client: httpx.AsyncClient, sender: str) -> None:
        self.client = client
        self.sender = sender

    async def send(self, message: EmailMessage) -> None:
        body = {
            "From": self.sender,
            "To": message.to,
            "Subject": message.subject,
            "TextBody": message.body,
            "Tag": message.tag,
            "MessageStream": "outbound",
        }
        try:
            response = await self.client.post("/email", json=body)
        except httpx.HTTPError as error:
            raise EmailNotSentError(type(error).__name__) from error
        if response.is_error:
            raise EmailNotSentError(f"http_{response.status_code}")


class SmtpConnection(Protocol):
    def starttls(self, *, context: ssl.SSLContext) -> object: ...
    def login(self, user: str, password: str) -> object: ...
    def send_message(self, msg: MimeMessage) -> object: ...
    def quit(self) -> object: ...


SmtpConnect = Callable[[str, int], SmtpConnection]


def smtp_connect(host: str, port: int) -> SmtpConnection:
    return smtplib.SMTP(host, port, timeout=10)


@dataclass(frozen=True)
class SmtpEmailSender:
    settings: EmailSettings
    connect: SmtpConnect = smtp_connect

    async def send(self, message: EmailMessage) -> None:
        mime = MimeMessage()
        mime["From"] = self.settings.email_from
        mime["To"] = message.to
        mime["Subject"] = message.subject
        mime.set_content(message.body)
        try:
            await asyncio.to_thread(self.deliver, mime)
        except (smtplib.SMTPException, OSError) as error:
            raise EmailNotSentError(type(error).__name__) from error

    def deliver(self, mime: MimeMessage) -> None:
        connection = self.connect(self.settings.smtp_host, self.settings.smtp_port)
        try:
            connection.starttls(context=ssl.create_default_context())
            password = self.settings.smtp_password.get_secret_value()
            connection.login(self.settings.smtp_username, password)
            connection.send_message(mime)
        finally:
            connection.quit()


def postmark_client(
    settings: EmailSettings, transport: httpx.AsyncBaseTransport | None = None
) -> httpx.AsyncClient:
    headers = {
        "Accept": "application/json",
        "X-Postmark-Server-Token": settings.postmark_server_token.get_secret_value(),
    }
    return httpx.AsyncClient(
        base_url=settings.postmark_base_url, headers=headers, timeout=10.0, transport=transport
    )


def email_sender(settings: EmailSettings, client: httpx.AsyncClient | None = None) -> EmailSender:
    if settings.email_provider is EmailProvider.MEMORY:
        return MemoryEmailSender()
    if settings.email_provider is EmailProvider.FILE:
        return FileEmailSender(Path(settings.email_outbox_dir))
    if settings.email_provider is EmailProvider.SMTP:
        return SmtpEmailSender(settings)
    return PostmarkEmailSender(client or postmark_client(settings), settings.email_from)
