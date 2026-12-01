from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from haatly.catalog.public import CATEGORY_NAMES, COLOUR_SWATCHES, FABRICS

HERE = Path(__file__).resolve().parent.parent
TEMPLATES = HERE / "templates"
RAZORPAY = "https://checkout.razorpay.com"
BASE_POLICY = (
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self'",
    "img-src 'self' data:",
    "font-src 'self'",
    "connect-src 'self'",
    "manifest-src 'self'",
    "worker-src 'self'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
    "object-src 'none'",
)
PAY_POLICY = (
    "default-src 'self'",
    f"script-src 'self' {RAZORPAY}",
    f"frame-src {RAZORPAY} https://api.razorpay.com",
    f"connect-src 'self' {RAZORPAY} https://api.razorpay.com https://lumberjack.razorpay.com",
    "style-src 'self'",
    "img-src 'self' data: https:",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
    "object-src 'none'",
)
FLASHES = {
    "added_to_cart": "Added to your bag.",
    "removed": "Removed.",
    "saved": "Saved.",
    "wishlisted": "Saved to your wishlist.",
    "unwishlisted": "Removed from your wishlist.",
    "signed_out": "You are signed out.",
    "signed_in": "Welcome back.",
    "check_email": "Check your email for a link to continue.",
    "password_changed": "Your password is changed.",
    "requested": "Your request was sent to the store.",
    "joined": "You are now a member of this store.",
    "order_cancelled": "The order is cancelled.",
    "return_requested": "Your return request was sent to the store.",
    "store_created": "Your store was created. An administrator will review it.",
    "done": "Done.",
    "uploaded": "Image uploaded.",
}
FLASH_COOKIE = "haatly_flash"
PIN_COOKIE = "haatly_pin"
ONE_YEAR = 365 * 24 * 3600


def rupees(paise: int | None) -> str:
    if paise is None:
        return ""
    whole, part = divmod(int(paise), 100)
    digits = str(whole)
    if len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        groups: list[str] = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        digits = ",".join([*groups, tail])
    return f"₹{digits}" if part == 0 else f"₹{digits}.{part:02d}"


def day(value: str | datetime | None) -> str:
    if value is None:
        return ""
    moment = datetime.fromisoformat(value) if isinstance(value, str) else value
    return moment.strftime("%d %b %Y")


def status_label(value: str) -> str:
    return value.replace("_", " ").capitalize()


def with_query(request: Request, **changes: Any) -> str:
    pairs = [(k, v) for k, v in request.query_params.multi_items() if k not in changes]
    for key, value in changes.items():
        if value is None:
            continue
        values = value if isinstance(value, list) else [value]
        pairs += [(key, str(item)) for item in values]
    query = urlencode(pairs)
    return f"{request.url.path}?{query}" if query else request.url.path


def safe_next(target: str | None, fallback: str = "/") -> str:
    if not target or not target.startswith("/") or target[1:2] in {"/", "\\"}:
        return fallback
    return target


def here(request: Request) -> str:
    if request.method == "GET":
        path = request.url.path
        return f"{path}?{request.url.query}" if request.url.query else path
    referer = urlsplit(request.headers.get("referer", ""))
    if referer.netloc != request.url.netloc:
        return "/"
    path = f"{referer.path}?{referer.query}" if referer.query else referer.path
    return safe_next(path)


def environment() -> Environment:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES)),
        autoescape=select_autoescape(["html"]),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["rupees"] = rupees
    env.filters["day"] = day
    env.filters["status"] = status_label
    env.filters["urlquote"] = lambda value: quote(str(value), safe="")
    env.globals["CATEGORIES"] = CATEGORY_NAMES
    env.globals["COLOURS"] = COLOUR_SWATCHES
    env.globals["FABRICS"] = FABRICS
    env.globals["with_query"] = with_query
    env.globals["here"] = here
    return env


ENV = environment()


def security_headers(policy: tuple[str, ...], private: bool) -> dict[str, str]:
    headers = {
        "Content-Security-Policy": "; ".join(policy),
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "same-origin",
        "X-Frame-Options": "DENY",
    }
    headers["Cache-Control"] = "no-store" if private else "no-cache"
    return headers


def flash_of(request: Request) -> str | None:
    return FLASHES.get(request.cookies.get(FLASH_COOKIE, ""))


def html(
    request: Request,
    template: str,
    context: dict[str, Any],
    *,
    status: int = 200,
    pay: bool = False,
) -> HTMLResponse:
    page = ENV.get_template(template)
    body = page.render(request=request, flash=flash_of(request), **context)
    headers = security_headers(PAY_POLICY if pay else BASE_POLICY, private=True)
    response = HTMLResponse(body, status_code=status, headers=headers)
    if FLASH_COOKIE in request.cookies:
        response.delete_cookie(FLASH_COOKIE, path="/")
    for cookie in context.get("set_cookies", ()):
        response.headers.append("set-cookie", cookie)
    return response


def fragment(request: Request, template: str, context: dict[str, Any]) -> HTMLResponse:
    body = ENV.get_template(template).render(request=request, **context)
    return HTMLResponse(body, headers=security_headers(BASE_POLICY, private=True))


def redirect(
    to: str, *, flash: str | None = None, cookies: list[str] | None = None, htmx: bool = False
) -> Response:
    response: Response
    if htmx:
        response = Response(status_code=204, headers={"HX-Redirect": to})
    else:
        response = RedirectResponse(to, status_code=303)
    if flash is not None:
        response.set_cookie(FLASH_COOKIE, flash, max_age=60, path="/", samesite="lax", secure=True)
    for cookie in cookies or ():
        response.headers.append("set-cookie", cookie)
    return response
