import base64
import binascii
import json
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from haatly.catalog.domain.model import ProductVisibility

MAX_BROWSE_PAGE = 48
DEFAULT_BROWSE_PAGE = 24


class BrowseSort(StrEnum):
    RELEVANCE = "relevance"
    PRICE = "price"
    NEWEST = "newest"


class InvalidBrowseCursorError(ValueError):
    pass


@dataclass(frozen=True)
class BrowseCursor:
    sort: BrowseSort
    values: tuple[str, ...]

    def encode(self) -> str:
        raw = json.dumps([self.sort.value, *self.values], separators=(",", ":"))
        return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")

    @classmethod
    def decode(cls, text: str, sort: BrowseSort) -> "BrowseCursor":
        try:
            padded = text + "=" * (-len(text) % 4)
            parts = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        except (ValueError, binascii.Error, UnicodeError) as error:
            raise InvalidBrowseCursorError from error
        if not isinstance(parts, list) or not parts or parts[0] != sort.value:
            raise InvalidBrowseCursorError
        if not all(isinstance(part, str) for part in parts[1:]):
            raise InvalidBrowseCursorError
        return cls(sort, tuple(parts[1:]))


@dataclass(frozen=True)
class BrowseQuery:
    text: str | None = None
    category: str | None = None
    fabrics: tuple[str, ...] = ()
    sizes: tuple[str, ...] = ()
    colours: tuple[str, ...] = ()
    min_paise: int | None = None
    max_paise: int | None = None
    store_ids: tuple[UUID, ...] | None = None
    sort: BrowseSort = BrowseSort.NEWEST
    after: BrowseCursor | None = None
    limit: int = DEFAULT_BROWSE_PAGE

    @property
    def effective_sort(self) -> BrowseSort:
        if self.sort is BrowseSort.RELEVANCE and not self.text:
            return BrowseSort.NEWEST
        return self.sort

    @property
    def filters_variants(self) -> bool:
        return bool(self.sizes or self.colours) or self.price_bounded

    @property
    def price_bounded(self) -> bool:
        return self.min_paise is not None or self.max_paise is not None


@dataclass(frozen=True)
class BrowseItem:
    product_id: UUID
    store_id: UUID
    store_name: str
    title: str
    visibility: ProductVisibility
    category: str
    price_from_paise: int | None
    created_at: datetime
    rank: float

    def cursor(self, sort: BrowseSort) -> BrowseCursor:
        if sort is BrowseSort.PRICE:
            hidden = self.price_from_paise is None
            price = 0 if hidden else self.price_from_paise
            return BrowseCursor(sort, ("1" if hidden else "0", str(price), str(self.product_id)))
        if sort is BrowseSort.RELEVANCE:
            return BrowseCursor(sort, (repr(self.rank), str(self.product_id)))
        return BrowseCursor(sort, (self.created_at.isoformat(), str(self.product_id)))


@dataclass(frozen=True)
class BrowsePage:
    items: tuple[BrowseItem, ...]
    next_after: str | None
