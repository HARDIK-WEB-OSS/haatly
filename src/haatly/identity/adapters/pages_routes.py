from functools import cache
from pathlib import Path
from string import Template

from fastapi import APIRouter, status
from fastapi.responses import HTMLResponse, Response

from haatly.identity.domain.model import PRIVACY_VERSION
from haatly.platform.public import ApiError

PAGES = Path(__file__).resolve().parent / "pages"
POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)
HEADERS = {
    "Content-Security-Policy": POLICY,
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}
ACTIONS = frozenset({"verify", "reset"})


@cache
def page_text(name: str) -> str:
    return (PAGES / name).read_text(encoding="utf-8")


router = APIRouter(include_in_schema=False)


@router.get("/privacy")
async def privacy() -> HTMLResponse:
    html = Template(page_text("privacy.html")).substitute(version=PRIVACY_VERSION)
    return HTMLResponse(html, headers=HEADERS)


@router.get("/account/{action}")
async def account(action: str) -> HTMLResponse:
    if action not in ACTIONS:
        raise ApiError(status.HTTP_404_NOT_FOUND, "not_found", "no such page")
    html = Template(page_text("account.html")).substitute(action=action)
    return HTMLResponse(html, headers=HEADERS | {"Cache-Control": "no-store"})


@router.get("/static/account.js")
async def account_script() -> Response:
    return Response(
        page_text("account.js"),
        media_type="text/javascript; charset=utf-8",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-cache"},
    )
