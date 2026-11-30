from dataclasses import dataclass
from urllib.parse import parse_qs
from uuid import UUID

from fastapi import Request

MAX_FORM_BYTES = 64 * 1024


class FormTooLargeError(ValueError):
    pass


@dataclass(frozen=True)
class Form:
    values: dict[str, list[str]]

    def get(self, name: str, default: str = "") -> str:
        found = self.values.get(name)
        return found[0].strip() if found else default

    def all(self, name: str) -> list[str]:
        return [value.strip() for value in self.values.get(name, []) if value.strip()]

    def number(self, name: str, default: int = 0) -> int:
        raw = self.get(name)
        return int(raw) if raw.lstrip("-").isdigit() else default

    def uuid(self, name: str) -> UUID | None:
        try:
            return UUID(self.get(name))
        except ValueError:
            return None

    def checked(self, name: str) -> bool:
        return self.get(name) in {"on", "true", "1", "yes"}


async def form_of(request: Request) -> Form:
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_FORM_BYTES:
            raise FormTooLargeError
    text = bytes(body).decode("utf-8", errors="replace")
    return Form(parse_qs(text, keep_blank_values=True, max_num_fields=200))


def paise_of(raw: str) -> int | None:
    cleaned = raw.replace(",", "").replace("₹", "").strip()
    if not cleaned:
        return None
    whole, _, part = cleaned.partition(".")
    if not whole.isdigit() or (part and not (part.isdigit() and len(part) <= 2)):
        return None
    return int(whole) * 100 + (int(part.ljust(2, "0")) if part else 0)
