import json
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Self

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


class InsecureEmailSettingsError(ValueError):
    pass


class EmailSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="HAATLY_", env_file=".env", extra="ignore")

    environment: str = "development"
    email_provider: EmailProvider = EmailProvider.FILE
    email_from: str = "Haatly <no-reply@localhost>"
    email_outbox_dir: str = "build/email-outbox"
    postmark_server_token: SecretStr = SecretStr("")
    postmark_base_url: str = "https://api.postmarkapp.com"

    @model_validator(mode="after")
    def refuse_local_email_in_production(self) -> Self:
        if self.environment != "production":
            return self
        if self.email_provider is not EmailProvider.POSTMARK:
            raise InsecureEmailSettingsError("production must send real email")
        if not self.postmark_server_token.get_secret_value():
            raise InsecureEmailSettingsError("production needs HAATLY_POSTMARK_SERVER_TOKEN")
        return self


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
    return PostmarkEmailSender(client or postmark_client(settings), settings.email_from)
