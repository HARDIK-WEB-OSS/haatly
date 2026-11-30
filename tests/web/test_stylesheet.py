import re
from pathlib import Path

from haatly.catalog.public import COLOURS

WEB = Path(__file__).resolve().parents[2] / "src" / "haatly" / "web"
CLASS_ATTRIBUTE = re.compile(r'class="([^"]*)"')
SPECIAL = re.compile(r"([:\[\]/.()%,#!@'&>=*+~^$|])")
NOT_STYLING = frozenset({"group"})


def escaped(token: str) -> str:
    return "." + SPECIAL.sub(r"\\\1", token)


def template_classes() -> set[str]:
    found: set[str] = set()
    for path in (WEB / "templates").rglob("*.html"):
        for value in CLASS_ATTRIBUTE.findall(path.read_text(encoding="utf-8")):
            plain = re.sub(r"\{\{.*?\}\}|\{%.*?%\}", " ", value)
            found |= {token for token in plain.split() if token}
    return found - NOT_STYLING


def test_every_class_in_the_templates_is_in_the_committed_stylesheet() -> None:
    css = (WEB / "static" / "app.css").read_text(encoding="utf-8")
    missing = sorted(token for token in template_classes() if escaped(token) not in css)
    assert missing == [], f"rebuild with ./tasks.ps1 css, or fix these classes: {missing}"


def test_every_colour_has_a_swatch() -> None:
    css = (WEB / "static" / "app.css").read_text(encoding="utf-8")
    assert [name for name in COLOURS if f".swatch-{name}" not in css] == []


def test_dynamic_classes_used_in_templates_are_built() -> None:
    css = (WEB / "static" / "app.css").read_text(encoding="utf-8")
    for token in ("chip-on", "chip", "bg-brand-700", "bg-gray-400"):
        assert escaped(token) in css
