from functools import cache
from html import escape
from pathlib import Path
from string import Template
from uuid import UUID

from fastapi import APIRouter, Request, Response, status
from fastapi.responses import HTMLResponse

from haatly.ordering.public import OrderDesk, OrderNotFoundError
from haatly.platform.public import ApiError
from haatly.stores.public import UserContextDep

PAGES = Path(__file__).resolve().parent / "pages"
RAZORPAY = "https://checkout.razorpay.com"
CONTENT_SECURITY_POLICY = "; ".join(
    (
        "default-src 'self'",
        f"script-src 'self' {RAZORPAY}",
        f"frame-src {RAZORPAY}",
        f"connect-src 'self' {RAZORPAY}",
        "img-src 'self' data:",
        "style-src 'self'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    )
)
PAGE_HEADERS = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "Cache-Control": "no-store",
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
}
STATIC = {
    "checkout.js": "text/javascript; charset=utf-8",
    "checkout.css": "text/css; charset=utf-8",
}


@cache
def page_text(name: str) -> str:
    return (PAGES / name).read_text(encoding="utf-8")


def rupees(paise: int) -> str:
    return f"{paise // 100}.{paise % 100:02d}"


router = APIRouter(include_in_schema=False)


@router.get("/checkout/{order_id}")
async def checkout_page(request: Request, order_id: UUID, context: UserContextDep) -> HTMLResponse:
    desk: OrderDesk = request.app.state.order_desk
    try:
        order = await desk.get(context, order_id)
    except OrderNotFoundError as error:
        raise ApiError(status.HTTP_404_NOT_FOUND, "not_found", "no such order") from error
    html = Template(page_text("checkout.html")).substitute(
        order_id=escape(str(order.id)),
        amount_paise=str(order.total_paise),
        amount_rupees=escape(rupees(order.total_paise)),
    )
    return HTMLResponse(html, headers=PAGE_HEADERS)


@router.get("/static/{name}")
async def static_file(name: str) -> Response:
    media_type = STATIC.get(name)
    if media_type is None:
        raise ApiError(status.HTTP_404_NOT_FOUND, "not_found", "no such file")
    headers = {"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"}
    return Response(page_text(name), media_type=media_type, headers=headers)
