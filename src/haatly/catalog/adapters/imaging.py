import asyncio
import io
import secrets
import warnings

from PIL import Image, ImageOps, UnidentifiedImageError

from haatly.catalog.domain.images import (
    IMAGE_WIDTHS,
    MAX_IMAGE_BYTES,
    InvalidImageError,
    PreparedImage,
)

MAX_PIXELS = 40_000_000
MAX_SIDE = 10_000
MIN_SIDE = 200
SIGNATURES = {
    "jpeg": (b"\xff\xd8\xff",),
    "png": (b"\x89PNG\r\n\x1a\n",),
}
PIL_FORMATS = {"jpeg": "JPEG", "png": "PNG", "webp": "WEBP"}
WEBP_QUALITY = 80


def sniff(data: bytes) -> str:
    for kind, prefixes in SIGNATURES.items():
        if data.startswith(prefixes):
            return kind
    if len(data) > 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    raise InvalidImageError("unsupported_type")


def opened(data: bytes, kind: str) -> Image.Image:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            image = Image.open(io.BytesIO(data), formats=[PIL_FORMATS[kind]])
            check_size(image.width, image.height)
            image.load()
    except InvalidImageError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise InvalidImageError("unreadable") from None
    except (OSError, SyntaxError, ValueError):
        raise InvalidImageError("unreadable") from None
    return image


def check_size(width: int, height: int) -> None:
    if width * height > MAX_PIXELS or max(width, height) > MAX_SIDE:
        raise InvalidImageError("too_many_pixels")
    if min(width, height) < MIN_SIDE:
        raise InvalidImageError("too_small")


def encoded(image: Image.Image, width: int) -> bytes:
    target = min(width, image.width)
    height = max(1, round(image.height * target / image.width))
    resized = (
        image if target == image.width else image.resize((target, height), Image.Resampling.LANCZOS)
    )
    out = io.BytesIO()
    resized.save(out, format="WEBP", quality=WEBP_QUALITY, method=4)
    return out.getvalue()


def prepare_image(data: bytes) -> PreparedImage:
    if len(data) > MAX_IMAGE_BYTES:
        raise InvalidImageError("too_large")
    kind = sniff(data)
    source = opened(data, kind)
    upright = ImageOps.exif_transpose(source)
    clean = upright.convert("RGBA" if "A" in upright.getbands() else "RGB")
    renditions = {width: encoded(clean, width) for width in IMAGE_WIDTHS}
    return PreparedImage(renditions, clean.width, clean.height)


class PillowImageProcessor:
    async def prepare(self, data: bytes) -> PreparedImage:
        return await asyncio.to_thread(prepare_image, data)


class SecretImageKeys:
    def new_key(self) -> str:
        return secrets.token_urlsafe(24)
