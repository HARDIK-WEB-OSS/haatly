from typing import Any
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import Response

from haatly.identity.public import PRIVACY_VERSION
from haatly.web.adapters.context import VisitDep
from haatly.web.adapters.forms import form_of
from haatly.web.adapters.internal import ApiFailure
from haatly.web.adapters.render import html, redirect, safe_next

router = APIRouter(include_in_schema=False)
ADDRESS_FIELDS = ("label", "name", "phone", "line", "city", "pin_code")
ERRORS = {
    "invalid_credentials": "That email and password do not match.",
    "rate_limited": "Too many attempts. Wait a while and try again.",
    "weak_password": "Use at least 10 characters for your password.",
    "validation_error": "Check the details and try again.",
    "consent_required": "Accept the privacy notice to create an account.",
    "invalid_token": "This link is not valid any more. Ask for a new one.",
    "wrong_password": "Your current password is not right.",
    "invalid_address": "Check the address: a 10-digit mobile number and a 6-digit PIN code.",
    "limit_reached": "You have saved the most addresses allowed. Remove one first.",
    "close_store_first": "Close your store before deleting your account.",
    "slug_taken": "That store address is taken. Try another.",
    "email_not_verified": "Confirm your email address first. We can send the link again.",
    "already_has_store": "You already have a store.",
}


def message(failure: ApiFailure) -> str:
    return ERRORS.get(failure.code, "Something went wrong. Try again.")


@router.get("/login")
async def login_page(request: Request, visit: VisitDep) -> Response:
    if visit.signed_in:
        return redirect(safe_next(request.query_params.get("next")))
    return html(request, "account/login.html", visit.page(error="", email=""))


@router.post("/login")
async def login(request: Request, visit: VisitDep) -> Response:
    form = await form_of(request)
    body = {"email": form.get("email"), "password": form.get("password")}
    try:
        await visit.api.write("POST", "/auth/login", body)
    except ApiFailure as failure:
        context = visit.page(error=message(failure), email=form.get("email"))
        return html(request, "account/login.html", context, status=400)
    target = safe_next(form.get("next"))
    return redirect(target, flash="signed_in", cookies=visit.api.set_cookies)


@router.post("/logout")
async def logout(visit: VisitDep) -> Response:
    if visit.signed_in:
        await visit.api.write("POST", "/auth/logout")
    return redirect("/", flash="signed_out", cookies=visit.api.set_cookies)


@router.get("/register")
async def register_page(request: Request, visit: VisitDep) -> Response:
    context = visit.page(error="", email="", privacy_version=PRIVACY_VERSION)
    return html(request, "account/register.html", context)


@router.post("/register")
async def register(request: Request, visit: VisitDep) -> Response:
    form = await form_of(request)
    if not form.checked("consent"):
        failure = ApiFailure(422, "consent_required", "")
    else:
        body = {
            "email": form.get("email"),
            "password": form.get("password"),
            "privacy_version": PRIVACY_VERSION,
        }
        try:
            await visit.api.write("POST", "/auth/register", body)
        except ApiFailure as error:
            failure = error
        else:
            return redirect("/login", flash="check_email")
    context = visit.page(
        error=message(failure), email=form.get("email"), privacy_version=PRIVACY_VERSION
    )
    return html(request, "account/register.html", context, status=400)


@router.get("/forgot")
async def forgot_page(request: Request, visit: VisitDep) -> Response:
    return html(request, "account/forgot.html", visit.page(error=""))


@router.post("/forgot")
async def forgot(request: Request, visit: VisitDep) -> Response:
    form = await form_of(request)
    try:
        await visit.api.write("POST", "/auth/password-reset", {"email": form.get("email")})
    except ApiFailure as failure:
        return html(request, "account/forgot.html", visit.page(error=message(failure)), status=400)
    return redirect("/login", flash="check_email")


@router.get("/account/reset")
async def reset_page(request: Request, visit: VisitDep) -> Response:
    token = request.query_params.get("token", "")
    return html(request, "account/reset.html", visit.page(error="", token=token))


@router.post("/account/reset")
async def reset(request: Request, visit: VisitDep) -> Response:
    form = await form_of(request)
    body = {"token": form.get("token"), "new_password": form.get("new_password")}
    try:
        await visit.api.write("POST", "/auth/password-reset/confirm", body)
    except ApiFailure as failure:
        context = visit.page(error=message(failure), token=form.get("token"))
        return html(request, "account/reset.html", context, status=400)
    return redirect("/login", flash="password_changed")


@router.get("/account/verify")
async def verify_page(request: Request, visit: VisitDep) -> Response:
    token = request.query_params.get("token", "")
    return html(request, "account/verify.html", visit.page(token=token, result=None))


@router.post("/account/verify")
async def verify(request: Request, visit: VisitDep) -> Response:
    form = await form_of(request)
    try:
        await visit.api.write("POST", "/auth/verify", {"token": form.get("token")})
    except ApiFailure:
        return html(request, "account/verify.html", visit.page(token="", result="failed"))
    return html(request, "account/verify.html", visit.page(token="", result="verified"))


@router.get("/account")
async def account(request: Request, visit: VisitDep) -> Response:
    visit.require()
    store = await visit.api.maybe("/seller/store")
    return html(request, "account/home.html", visit.page(store=store))


@router.post("/account/verification")
async def resend(visit: VisitDep) -> Response:
    visit.require()
    try:
        await visit.api.write("POST", "/me/verification")
    except ApiFailure:
        return redirect("/account")
    return redirect("/account", flash="check_email")


@router.get("/account/password")
async def password_page(request: Request, visit: VisitDep) -> Response:
    visit.require()
    return html(request, "account/password.html", visit.page(error=""))


@router.post("/account/password")
async def change_password(request: Request, visit: VisitDep) -> Response:
    visit.require()
    form = await form_of(request)
    body = {
        "current_password": form.get("current_password"),
        "new_password": form.get("new_password"),
    }
    try:
        await visit.api.write("POST", "/me/password", body)
    except ApiFailure as failure:
        return html(
            request, "account/password.html", visit.page(error=message(failure)), status=400
        )
    return redirect("/account", flash="password_changed", cookies=visit.api.set_cookies)


@router.get("/account/addresses")
async def addresses(request: Request, visit: VisitDep) -> Response:
    visit.require()
    found = await visit.api.get("/me/addresses")
    context = visit.page(addresses=found, error="", values={})
    return html(request, "account/addresses.html", context)


@router.post("/account/addresses")
async def add_address(request: Request, visit: VisitDep) -> Response:
    visit.require()
    form = await form_of(request)
    body = {name: form.get(name) for name in ADDRESS_FIELDS}
    try:
        await visit.api.write("POST", "/me/addresses", body)
    except ApiFailure as failure:
        found = await visit.api.get("/me/addresses")
        context = visit.page(addresses=found, error=message(failure), values=body)
        return html(request, "account/addresses.html", context, status=400)
    return redirect("/account/addresses", flash="saved")


@router.post("/account/addresses/{address_id}/delete")
async def delete_address(address_id: UUID, visit: VisitDep) -> Response:
    visit.require()
    await visit.api.write("DELETE", f"/me/addresses/{address_id}")
    return redirect("/account/addresses", flash="removed")


@router.get("/account/memberships")
async def memberships(request: Request, visit: VisitDep) -> Response:
    visit.require()
    page = await visit.api.get("/me/memberships", {"limit": 200})
    stores: list[dict[str, Any]] = []
    for item in page["items"]:
        store = await visit.api.maybe(f"/stores/{item['store_id']}")
        stores.append({"membership": item, "store": store})
    return html(request, "account/memberships.html", visit.page(entries=stores))


@router.get("/join")
async def invitation_page(request: Request, visit: VisitDep) -> Response:
    token = request.query_params.get("token", "")
    return html(request, "account/join.html", visit.page(token=token, error=""))


@router.post("/join")
async def accept_invitation(request: Request, visit: VisitDep) -> Response:
    visit.require()
    form = await form_of(request)
    try:
        await visit.api.write("POST", "/invitations/accept", {"token": form.get("token")})
    except ApiFailure:
        context = visit.page(token="", error="This invitation is not valid any more.")
        return html(request, "account/join.html", context, status=400)
    return redirect("/account/memberships", flash="joined")


@router.get("/account/delete")
async def delete_page(request: Request, visit: VisitDep) -> Response:
    visit.require()
    return html(request, "account/delete.html", visit.page(error=""))


@router.post("/account/delete")
async def delete_account(request: Request, visit: VisitDep) -> Response:
    visit.require()
    form = await form_of(request)
    try:
        await visit.api.write("DELETE", "/me", {"password": form.get("password")})
    except ApiFailure as failure:
        return html(request, "account/delete.html", visit.page(error=message(failure)), status=400)
    return redirect("/", flash="signed_out", cookies=visit.api.set_cookies)


@router.get("/privacy")
async def privacy(request: Request, visit: VisitDep) -> Response:
    context = visit.page(version=PRIVACY_VERSION)
    return html(request, "account/privacy.html", context)


@router.get("/terms")
async def terms(request: Request, visit: VisitDep) -> Response:
    return html(request, "account/terms.html", visit.page())
