import re
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

MAX_CART_LINES = 50
MAX_LINE_QUANTITY = 10
MAX_WISHLIST = 200
MAX_ADDRESSES = 10
PIN_PATTERN = re.compile(r"[1-9][0-9]{5}")
PHONE_PATTERN = re.compile(r"[6-9][0-9]{9}")
FIELD_LIMITS = {"label": 30, "name": 80, "line": 300, "city": 80}


class ShoppingNotFoundError(LookupError):
    pass


class ShoppingLimitError(ValueError):
    def __init__(self, what: str) -> None:
        super().__init__(what)
        self.what = what


class InvalidAddressError(ValueError):
    def __init__(self, field: str) -> None:
        super().__init__(field)
        self.field = field


def clean_phone(raw: str) -> str:
    digits = re.sub(r"[\s-]", "", raw)
    if digits.startswith("+91"):
        digits = digits[3:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return digits


@dataclass(frozen=True)
class AddressDraft:
    label: str
    name: str
    phone: str
    line: str
    city: str
    pin_code: str

    def checked(self) -> "AddressDraft":
        values = {key: str(getattr(self, key)).strip() for key in vars(self)}
        values["phone"] = clean_phone(values["phone"])
        for field, limit in FIELD_LIMITS.items():
            if not 0 < len(values[field]) <= limit:
                raise InvalidAddressError(field)
        if PIN_PATTERN.fullmatch(values["pin_code"]) is None:
            raise InvalidAddressError("pin_code")
        if PHONE_PATTERN.fullmatch(values["phone"]) is None:
            raise InvalidAddressError("phone")
        return AddressDraft(**values)


@dataclass(frozen=True)
class Address:
    id: UUID
    user_id: UUID
    label: str
    name: str
    phone: str
    line: str
    city: str
    pin_code: str
    created_at: datetime

    def snapshot(self) -> str:
        return f"{self.name}, {self.line}, {self.city} {self.pin_code}. Phone {self.phone}"


@dataclass(frozen=True)
class CartLine:
    variant_id: UUID
    product_id: UUID
    store_id: UUID
    quantity: int
    store_name: str | None
    title: str | None
    label: str | None
    size: str | None
    colour: str | None
    price_paise: int | None

    @property
    def available(self) -> bool:
        return self.title is not None and self.price_paise is not None

    @property
    def total_paise(self) -> int:
        return 0 if self.price_paise is None else self.price_paise * self.quantity


@dataclass(frozen=True)
class StoreCart:
    store_id: UUID
    store_name: str | None
    lines: tuple[CartLine, ...]

    @property
    def ready(self) -> tuple[CartLine, ...]:
        return tuple(line for line in self.lines if line.available)

    @property
    def total_paise(self) -> int:
        return sum(line.total_paise for line in self.ready)


def by_store(lines: list[CartLine]) -> list[StoreCart]:
    stores: dict[UUID, list[CartLine]] = {}
    for line in lines:
        stores.setdefault(line.store_id, []).append(line)
    return [
        StoreCart(
            store_id, next((ln.store_name for ln in group if ln.store_name), None), tuple(group)
        )
        for store_id, group in stores.items()
    ]


@dataclass(frozen=True)
class WishItem:
    product_id: UUID
    store_id: UUID
    title: str | None
    store_name: str | None
    price_from_paise: int | None
    members_only: bool
    created_at: datetime

    @property
    def available(self) -> bool:
        return self.title is not None
