import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
ICONS = ROOT / "src" / "haatly" / "web" / "static" / "icons"
BRAND = (163, 21, 90)
WHITE = (255, 255, 255)


def font(size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    for name in ("arialbd.ttf", "DejaVuSans-Bold.ttf", "Arial Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def icon(size: int, safe_zone: float) -> Image.Image:
    image = Image.new("RGB", (size, size), BRAND)
    draw = ImageDraw.Draw(image)
    letter = font(int(size * safe_zone))
    box = draw.textbbox((0, 0), "h", font=letter)
    width, height = box[2] - box[0], box[3] - box[1]
    position = ((size - width) / 2 - box[0], (size - height) / 2 - box[1])
    draw.text(position, "h", font=letter, fill=WHITE)
    return image


def main() -> int:
    ICONS.mkdir(parents=True, exist_ok=True)
    icon(192, 0.62).save(ICONS / "icon-192.png", optimize=True)
    icon(512, 0.62).save(ICONS / "icon-512.png", optimize=True)
    icon(512, 0.45).save(ICONS / "maskable-512.png", optimize=True)
    print("icons written to", ICONS.relative_to(ROOT))
    return 0


if __name__ == "__main__":
    sys.exit(main())
