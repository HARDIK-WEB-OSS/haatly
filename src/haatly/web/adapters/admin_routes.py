from typing import Any
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import Response

from haatly.web.adapters.context import Visit, VisitDep
from haatly.web.adapters.forms import form_of
from haatly.web.adapters.internal import ApiFailure
from haatly.web.adapters.render import html, redirect

router = APIRouter(include_in_schema=False)
commerce = APIRouter(include_in_schema=False)
NAV = (
    ("/admin", "Stores"),
    ("/admin/jobs", "Dead jobs"),
    ("/admin/reconciliation", "Reconciliation"),
    ("/admin/audit", "Audit log"),
    ("/admin/users", "Users"),
)
STATUSES = ("pending", "active", "suspended")


def admin_page(visit: Visit, current: str, **values: Any) -> dict[str, Any]:
    nav = [
        item
        for item in NAV
        if visit.checkout or item[0] in {"/admin", "/admin/audit", "/admin/users"}
    ]
    return visit.page(nav=nav, current=current, **values)


def forbidden(request: Request, visit: Visit) -> Response | None:
    visit.require()
    if not visit.is_admin:
        return html(request, "errors/404.html", visit.page(), status=404)
    return None


@router.get("/admin")
async def stores(request: Request, visit: VisitDep) -> Response:
    if (blocked := forbidden(request, visit)) is not None:
        return blocked
    wanted = request.query_params.get("status", "pending")
    wanted = wanted if wanted in STATUSES else "pending"
    page = await visit.api.get("/admin/stores", {"status": wanted, "limit": 100})
    context = admin_page(visit, "/admin", page=page, wanted=wanted, statuses=STATUSES)
    return html(request, "admin/stores.html", context)


@router.post("/admin/stores/{store_id}/{action}")
async def store_action(store_id: UUID, action: str, request: Request, visit: VisitDep) -> Response:
    if (blocked := forbidden(request, visit)) is not None:
        return blocked
    form = await form_of(request)
    back = f"/admin?status={form.get('status') or 'pending'}"
    try:
        if action in {"approve", "suspend", "reinstate"}:
            await visit.api.write("POST", f"/admin/stores/{store_id}/{action}")
        elif action == "fee":
            bps = form.number("platform_fee_bps", -1)
            await visit.api.write(
                "PUT", f"/admin/stores/{store_id}/platform-fee", {"platform_fee_bps": bps}
            )
    except ApiFailure:
        return redirect(back)
    return redirect(back, flash="done")


@commerce.get("/admin/jobs")
async def jobs(request: Request, visit: VisitDep) -> Response:
    if (blocked := forbidden(request, visit)) is not None:
        return blocked
    dead = await visit.api.get("/admin/jobs/dead", {"limit": 100})
    hooks = await visit.api.get("/admin/webhooks/dead-lettered", {"limit": 100})
    context = admin_page(visit, "/admin/jobs", dead=dead, hooks=hooks)
    return html(request, "admin/jobs.html", context)


@commerce.post("/admin/jobs/{job_id}/retry")
async def retry(job_id: UUID, request: Request, visit: VisitDep) -> Response:
    if (blocked := forbidden(request, visit)) is not None:
        return blocked
    try:
        await visit.api.write("POST", f"/admin/jobs/{job_id}/retry")
    except ApiFailure:
        return redirect("/admin/jobs")
    return redirect("/admin/jobs", flash="done")


@commerce.get("/admin/reconciliation")
async def reconciliation(request: Request, visit: VisitDep) -> Response:
    if (blocked := forbidden(request, visit)) is not None:
        return blocked
    found = await visit.api.get("/admin/reconciliation/exceptions", {"limit": 100})
    context = admin_page(visit, "/admin/reconciliation", items=found)
    return html(request, "admin/reconciliation.html", context)


@router.get("/admin/audit")
async def audit(request: Request, visit: VisitDep) -> Response:
    if (blocked := forbidden(request, visit)) is not None:
        return blocked
    params = {
        key: request.query_params[key]
        for key in ("before_at", "before_id")
        if request.query_params.get(key)
    }
    rows = await visit.api.get("/admin/audit", params)
    context = admin_page(visit, "/admin/audit", rows=rows)
    return html(request, "admin/audit.html", context)


@router.get("/admin/users")
async def users(request: Request, visit: VisitDep) -> Response:
    if (blocked := forbidden(request, visit)) is not None:
        return blocked
    email = request.query_params.get("email", "").strip()
    card = None
    searched = bool(email)
    if email:
        card = await visit.api.maybe("/admin/users", {"email": email})
    context = admin_page(visit, "/admin/users", card=card, email=email, searched=searched)
    return html(request, "admin/users.html", context)
