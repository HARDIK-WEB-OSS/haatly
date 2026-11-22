import base64
import binascii
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 100
MAX_CURSOR_LENGTH = 200


class InvalidCursorError(ValueError):
    pass


@dataclass(frozen=True)
class Cursor:
    created_at: datetime
    id: UUID


@dataclass(frozen=True)
class Page[T]:
    items: tuple[T, ...]
    next: Cursor | None


def encode_cursor(cursor: Cursor) -> str:
    raw = f"{cursor.created_at.isoformat()}|{cursor.id}".encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def decode_cursor(text: str) -> Cursor:
    if not 0 < len(text) <= MAX_CURSOR_LENGTH:
        raise InvalidCursorError
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)).decode("utf-8")
        stamp, identifier = raw.split("|")
        created_at = datetime.fromisoformat(stamp)
        cursor = Cursor(created_at, UUID(identifier))
    except (ValueError, binascii.Error) as error:
        raise InvalidCursorError from error
    if created_at.tzinfo is None:
        raise InvalidCursorError
    return cursor


def page_of[T](rows: Sequence[T], limit: int, key: Callable[[T], Cursor]) -> Page[T]:
    items = tuple(rows[:limit])
    more = len(rows) > limit
    return Page(items, key(items[-1]) if more and items else None)
