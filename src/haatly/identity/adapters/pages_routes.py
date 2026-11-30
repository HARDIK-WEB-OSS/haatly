from functools import cache
from html import escape
from pathlib import Path
from string import Template

from fastapi import APIRouter, Request, status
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


def policy_page(request: Request, name: str) -> HTMLResponse:
    settings = request.app.state.settings
    html = Template(page_text(name)).substitute(
        version=PRIVACY_VERSION,
        operator=escape(settings.operator_name),
        contact=escape(settings.support_email),
    )
    return HTMLResponse(html, headers=HEADERS)


@router.get("/privacy")
async def privacy(request: Request) -> HTMLResponse:
    return policy_page(request, "privacy.html")


@router.get("/terms")
async def terms(request: Request) -> HTMLResponse:
    return policy_page(request, "terms.html")


@router.get("/account/{action}")
async def account(action: str) -> HTMLResponse:
    if action not in ACTIONS:
        raise ApiError(status.HTTP_404_NOT_FOUND, "not_found", "no such page")
    html = Template(page_text("account.html")).substitute(action=action)
    return HTMLResponse(html, headers=HEADERS | {"Cache-Control": "no-store"})


def static_text(name: str, media_type: str) -> Response:
    return Response(
        page_text(name),
        media_type=media_type,
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-cache"},
    )


@router.get("/static/account.js")
async def account_script() -> Response:
    return static_text("account.js", "text/javascript; charset=utf-8")


@router.get("/static/site.css")
async def site_style() -> Response:
    return static_text("site.css", "text/css; charset=utf-8")
