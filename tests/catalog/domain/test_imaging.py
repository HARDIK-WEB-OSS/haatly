import io

import pytest
from PIL import Image

from haatly.catalog.public import IMAGE_WIDTHS, MAX_IMAGE_BYTES, InvalidImageError, prepare_image

ORIENTATION = 0x0112
MAKE = 0x010F


def picture(
    width: int = 900, height: int = 600, kind: str = "JPEG", *, exif: bool = False
) -> bytes:
    image = Image.new("RGB", (width, height), (200, 30, 90))
    out = io.BytesIO()
    if exif:
        tags = Image.Exif()
        tags[ORIENTATION] = 6
        tags[MAKE] = "SecretCam"
        image.save(out, format=kind, exif=tags.tobytes())
    else:
        image.save(out, format=kind)
    return out.getvalue()


def opened(data: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(data))
    image.load()
    return image


def test_renditions_are_webp_at_fixed_widths_without_exif() -> None:
    prepared = prepare_image(picture(2000, 1000, exif=True))
    assert sorted(prepared.renditions) == list(IMAGE_WIDTHS)
    assert (prepared.width, prepared.height) == (1000, 2000)
    for width, data in prepared.renditions.items():
        image = opened(data)
        assert image.format == "WEBP"
        assert image.width == min(width, 1000)
        assert "exif" not in image.info
        assert dict(image.getexif()) == {}
        assert b"SecretCam" not in data


def test_small_images_are_never_upscaled() -> None:
    prepared = prepare_image(picture(400, 300, "PNG"))
    assert [opened(prepared.renditions[w]).width for w in IMAGE_WIDTHS] == [320, 400, 400]


def test_png_with_alpha_and_webp_are_accepted() -> None:
    clear = Image.new("RGBA", (300, 300), (0, 0, 0, 0))
    out = io.BytesIO()
    clear.save(out, format="WEBP")
    assert opened(prepare_image(out.getvalue()).renditions[320]).mode == "RGBA"


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (b"<svg xmlns='http://www.w3.org/2000/svg'/>", "unsupported_type"),
        (b"GIF89a" + b"\x00" * 100, "unsupported_type"),
        (picture(kind="PNG")[:200], "unreadable"),
        (b"\xff\xd8\xff" + b"\x00" * 100, "unreadable"),
        (picture(100, 100), "too_small"),
        (picture(11000, 200, "PNG"), "too_many_pixels"),
        (b"\xff\xd8\xff" + b"\x00" * MAX_IMAGE_BYTES, "too_large"),
    ],
)
def test_bad_uploads_are_refused(data: bytes, reason: str) -> None:
    with pytest.raises(InvalidImageError) as refused:
        prepare_image(data)
    assert refused.value.reason == reason


def test_a_png_header_cannot_hide_a_jpeg_decoder_path() -> None:
    disguised = b"\x89PNG\r\n\x1a\n" + picture()[3:]
    with pytest.raises(InvalidImageError):
        prepare_image(disguised)
