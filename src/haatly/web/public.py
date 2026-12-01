from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import Response

from haatly.web.adapters import (
    account_routes,
    admin_routes,
    dev_routes,
    pwa_routes,
    seller_routes,
    shop_routes,
)
from haatly.web.adapters.context import SignInRequiredError, Visit
from haatly.web.adapters.forms import FormTooLargeError
from haatly.web.adapters.internal import ApiFailure, Internal
from haatly.web.adapters.pwa_routes import AndroidSettings
from haatly.web.adapters.render import here, html, redirect

CORE_PAGES = (
    pwa_routes.router,
    account_routes.router,
    shop_routes.router,
    seller_routes.router,
    admin_routes.router,
)
COMMERCE_PAGES = (shop_routes.commerce, seller_routes.commerce, admin_routes.commerce)
HEADINGS = {
    400: (
        "Check what you entered",
        "Some details were missing or not valid. Go back and try again.",
    ),
    401: ("Please sign in", "Sign in to continue."),
    403: ("Not allowed", "You do not have access to this page."),
    404: ("We could not find that page", "It may have moved, or it may be for members only."),
    422: (
        "Check what you entered",
        "Some details were missing or not valid. Go back and try again.",
    ),
    409: ("That did not work", "Something changed meanwhile. Go back and try again."),
    413: ("Too large", "That is more than we accept."),
    429: ("Slow down", "Too many attempts. Wait a while and try again."),
}


def error_visit(request: Request) -> Visit:
    settings = request.app.state.settings
    return Visit(request, Internal(request, settings.public_origin), settings)


def install_web(app: FastAPI, *, checkout: bool, simulated_payments: bool) -> None:
    app.state.android = AndroidSettings()
    app.state.web_simulated_payments = simulated_payments
    for router in CORE_PAGES:
        app.include_router(router)
    if checkout:
        for router in COMMERCE_PAGES:
            app.include_router(router)
        if simulated_payments:
            app.include_router(dev_routes.router)
    register_errors(app)


def register_errors(app: FastAPI) -> None:
    @app.exception_handler(SignInRequiredError)
    async def sign_in(request: Request, error: SignInRequiredError) -> Response:
        return redirect(f"/login?next={quote(error.next_path, safe='')}")

    @app.exception_handler(ApiFailure)
    async def api_failure(request: Request, error: ApiFailure) -> Response:
        if error.status == 401:
            return redirect(f"/login?next={quote(here(request), safe='')}")
        status = error.status if error.status in HEADINGS else 500
        heading, text = HEADINGS.get(status, ("Something went wrong", "Try again in a minute."))
        context = error_visit(request).page(
            heading=heading,
            text=text,
            request_id=getattr(request.state, "request_id", ""),
        )
        return html(request, "errors/error.html", context, status=status)

    @app.exception_handler(FormTooLargeError)
    async def too_large(request: Request, error: FormTooLargeError) -> Response:
        return await api_failure(request, ApiFailure(413, "too_large", ""))


__all__ = ["COMMERCE_PAGES", "CORE_PAGES", "AndroidSettings", "install_web"]
