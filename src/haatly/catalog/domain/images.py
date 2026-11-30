from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

IMAGE_WIDTHS = (320, 640, 1280)
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGES_PER_PRODUCT = 8
IMAGE_MEDIA_TYPE = "image/webp"


class ImageStatus(StrEnum):
    UPLOADING = "uploading"
    READY = "ready"
    DELETING = "deleting"


class InvalidImageError(ValueError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class TooManyImagesError(ValueError):
    pass


class InvalidImageOrderError(ValueError):
    pass


@dataclass(frozen=True)
class PreparedImage:
    renditions: dict[int, bytes]
    width: int
    height: int


@dataclass(frozen=True)
class ProductImage:
    id: UUID
    store_id: UUID
    product_id: UUID
    key: str
    status: ImageStatus
    position: int
    width: int
    height: int
    uploaded_by: UUID
    created_at: datetime


def object_key(key: str, width: int) -> str:
    return f"products/{key}/{width}.webp"


def object_keys(key: str) -> list[str]:
    return [object_key(key, width) for width in IMAGE_WIDTHS]


def image_path(key: str, width: int) -> str:
    return f"/media/{key}/{width}.webp"
