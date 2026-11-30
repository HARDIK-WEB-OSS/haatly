from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

MAX_PRICE_PAISE = 100_000_000_000
CATEGORY_NAMES = {
    "sarees": "Sarees",
    "kurtas": "Kurtas & Kurtis",
    "suits": "Salwar Suits",
    "lehengas": "Lehengas",
    "dupattas": "Dupattas & Stoles",
    "fabrics": "Fabrics",
    "men": "Men",
    "kids": "Kids",
    "home": "Home Textiles",
    "other": "Other",
}
CATEGORIES = tuple(CATEGORY_NAMES)
FABRICS = (
    "cotton",
    "silk",
    "linen",
    "georgette",
    "chiffon",
    "crepe",
    "rayon",
    "wool",
    "khadi",
    "polyester",
    "blend",
    "other",
)
COLOUR_SWATCHES = {
    "red": "#c62828",
    "maroon": "#6d1b2b",
    "pink": "#e91e63",
    "orange": "#ef6c00",
    "yellow": "#f9c80e",
    "gold": "#c9a227",
    "green": "#2e7d32",
    "teal": "#00796b",
    "blue": "#1e63c6",
    "navy": "#1a237e",
    "purple": "#6a1b9a",
    "black": "#111111",
    "white": "#ffffff",
    "cream": "#f5ecd7",
    "beige": "#d8c3a5",
    "brown": "#6d4c41",
    "grey": "#8a8a8a",
    "silver": "#c0c0c0",
    "multi": "linear-gradient(135deg, #c62828, #f9c80e, #1e63c6)",
}
COLOURS = tuple(COLOUR_SWATCHES)
MAX_SIZE_LENGTH = 20


class InvalidPriceError(ValueError):
    pass


class InvalidAttributeError(ValueError):
    pass


def check_attributes(
    category: str | None, fabric: str | None, size: str | None, colour: str | None
) -> None:
    if category is not None and category not in CATEGORIES:
        raise InvalidAttributeError("category")
    if fabric is not None and fabric not in FABRICS:
        raise InvalidAttributeError("fabric")
    if colour is not None and colour not in COLOURS:
        raise InvalidAttributeError("colour")
    if size is not None and not 0 < len(size) <= MAX_SIZE_LENGTH:
        raise InvalidAttributeError("size")


def check_price(paise: int) -> int:
    if isinstance(paise, bool) or not 0 < paise <= MAX_PRICE_PAISE:
        raise InvalidPriceError
    return paise


class ProductVisibility(StrEnum):
    PUBLIC = "public"
    MEMBERS = "members"


class ProductStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    ARCHIVED = "archived"


class VariantStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


@dataclass(frozen=True)
class Product:
    id: UUID
    store_id: UUID
    title: str
    description: str
    visibility: ProductVisibility
    status: ProductStatus
    created_at: datetime
    category: str = "other"
    fabric: str | None = None


@dataclass(frozen=True)
class Variant:
    id: UUID
    store_id: UUID
    product_id: UUID
    label: str
    status: VariantStatus
    price_paise: int
    created_at: datetime
    size: str | None = None
    colour: str | None = None


@dataclass(frozen=True)
class ProductDraft:
    title: str
    description: str
    visibility: ProductVisibility = ProductVisibility.PUBLIC
    category: str = "other"
    fabric: str | None = None


@dataclass(frozen=True)
class VariantDraft:
    label: str
    price_paise: int
    size: str | None = None
    colour: str | None = None


@dataclass(frozen=True)
class ProductChanges:
    title: str | None = None
    description: str | None = None
    visibility: ProductVisibility | None = None
    status: ProductStatus | None = None
    category: str | None = None
    fabric: str | None = None

    def values(self) -> dict[str, object]:
        return {key: value for key, value in vars(self).items() if value is not None}


@dataclass(frozen=True)
class VariantChanges:
    label: str | None = None
    status: VariantStatus | None = None
    price_paise: int | None = None
    size: str | None = None
    colour: str | None = None

    def variant_values(self) -> dict[str, object]:
        return {
            key: value
            for key in ("label", "status", "size", "colour")
            if (value := getattr(self, key)) is not None
        }


@dataclass(frozen=True)
class SellerProduct:
    product: Product
    variants: tuple[Variant, ...]


@dataclass(frozen=True)
class ShopVariant:
    id: UUID
    label: str
    price_paise: int | None
    size: str | None = None
    colour: str | None = None


@dataclass(frozen=True)
class ShopProduct:
    id: UUID
    store_id: UUID
    title: str
    description: str
    visibility: ProductVisibility
    price_from_paise: int | None
    category: str = "other"
    fabric: str | None = None


@dataclass(frozen=True)
class ShopProductDetail:
    product: ShopProduct
    variants: tuple[ShopVariant, ...]
