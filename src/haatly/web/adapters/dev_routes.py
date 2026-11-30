import secrets
from uuid import UUID

from fastapi import APIRouter
from fastapi.responses import Response

from haatly.web.adapters.context import VisitDep
from haatly.web.adapters.render import redirect

router = APIRouter(include_in_schema=False)


@router.post("/pay/simulate/{order_id}")
async def simulate_payment(order_id: UUID, visit: VisitDep) -> Response:
    visit.require()
    payment = await visit.api.get(f"/orders/{order_id}/payment")
    order = await visit.api.get(f"/orders/{order_id}")
    provider_order = payment.get("provider_order_id")
    if order["status"] == "pending_payment" and provider_order:
        captures = visit.request.app.state.commerce.captures
        await captures.record(provider_order, f"pay_{secrets.token_hex(7)}", order["total_paise"])
    return redirect(f"/orders/{order_id}", flash="done")
