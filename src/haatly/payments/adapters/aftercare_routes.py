from collections.abc import Awaitable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from haatly.ordering.public import InvalidTransitionError, NotAllowedToBuyError, OrderNotFoundError
from haatly.payments.app.aftercare import (
    InvalidRefundError,
    InvalidReturnError,
    Returns,
    SellerRefunds,
)
from haatly.payments.app.ports import RecordMissingError, ReturnRequest
from haatly.platform.public import (
    IDEMPOTENCY_HEADER,
    ApiError,
    NonBlank,
    NulStripped,
    Outcome,
    TenantContext,
    bounded,
    idempotent,
    read_for,
)
from haatly.stores.public import SellerContextDep, UserContextDep

Reason = Annotated[str, NulStripped, bounded(500), NonBlank]
MISSING = (OrderNotFoundError, NotAllowedToBuyError, RecordMissingError)
REFUSED = (InvalidRefundError, InvalidReturnError, InvalidTransitionError)


class RefundIn(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"examples": [{"amount_paise": 100, "reason": "goodwill"}]},
    )
    amount_paise: Annotated[int, Field(gt=0, le=100_000_000_000, strict=True)]
    reason: Reason


class ReturnIn(BaseModel):
    model_config = ConfigDict(
        extra="forbid", json_schema_extra={"examples": [{"reason": "the size is wrong"}]}
    )
    reason: Reason


class ReturnOut(BaseModel):
    id: UUID
    order_id: UUID
    status: str
    reason: str

    @classmethod
    def of(cls, request: ReturnRequest) -> "ReturnOut":
        return cls(
            id=request.id,
            order_id=request.order_id,
            status=request.status.value,
            reason=request.reason,
        )


def refunds_of(request: Request) -> SellerRefunds:
    service: SellerRefunds = request.app.state.seller_refunds
    return service


def returns_of(request: Request) -> Returns:
    service: Returns = request.app.state.returns
    return service


def refused(error: Exception) -> ApiError:
    return ApiError(status.HTTP_409_CONFLICT, "not_allowed_now", str(error))


def missing() -> ApiError:
    return ApiError(status.HTTP_404_NOT_FOUND, "not_found", "no such order")


router = APIRouter()


@router.post("/seller/orders/{order_id}/refunds")
async def refund_order(
    request: Request, order_id: UUID, body: RefundIn, context: SellerContextDep
) -> Response:
    key = request.headers.get(IDEMPOTENCY_HEADER, "")

    async def run() -> Outcome:
        try:
            amount = await refunds_of(request).request(
                context, order_id, body.amount_paise, body.reason, key
            )
        except MISSING as error:
            raise missing() from error
        except REFUSED as error:
            raise refused(error) from error
        return status.HTTP_202_ACCEPTED, {"order_id": str(order_id), "amount_paise": amount}

    return await idempotent(request, context, f"seller-refund:{context.store_id}", run)


async def guarded(call: Awaitable[ReturnRequest]) -> ReturnOut:
    try:
        return ReturnOut.of(await call)
    except MISSING as error:
        raise missing() from error
    except REFUSED as error:
        raise refused(error) from error


@router.post("/orders/{order_id}/returns", status_code=status.HTTP_201_CREATED)
async def request_return(
    request: Request, order_id: UUID, body: ReturnIn, context: UserContextDep
) -> ReturnOut:
    return await guarded(returns_of(request).request(context, order_id, body.reason))


async def decide(
    request: Request, return_id: UUID, context: TenantContext, action: str
) -> ReturnOut:
    return await guarded(returns_of(request).decide(context, return_id, action))


@router.post("/seller/returns/{return_id}/approve")
async def approve_return(request: Request, return_id: UUID, context: SellerContextDep) -> ReturnOut:
    return await decide(request, return_id, context, "approve")


@router.post("/seller/returns/{return_id}/reject")
async def reject_return(request: Request, return_id: UUID, context: SellerContextDep) -> ReturnOut:
    return await decide(request, return_id, context, "reject")


@router.post("/seller/returns/{return_id}/receive")
async def receive_return(request: Request, return_id: UUID, context: SellerContextDep) -> ReturnOut:
    return await decide(request, return_id, context, "receive")


RETURNS_FOR_STORE = text("""
SELECT id, order_id, status, reason
FROM payments.returns
WHERE store_id = :store
ORDER BY created_at DESC, id DESC
LIMIT 100
""")
RETURN_FOR_ORDER = text("""
SELECT id, order_id, status, reason FROM payments.returns WHERE order_id = :order
""")


@router.get("/seller/returns")
async def store_returns(request: Request, context: SellerContextDep) -> list[ReturnOut]:
    rows = await read_for(request, context, RETURNS_FOR_STORE, {"store": context.store_id})
    return [ReturnOut(id=r.id, order_id=r.order_id, status=r.status, reason=r.reason) for r in rows]


@router.get("/orders/{order_id}/return")
async def order_return(order_id: UUID, request: Request, context: UserContextDep) -> ReturnOut:
    rows = await read_for(request, context, RETURN_FOR_ORDER, {"order": order_id})
    if not rows:
        raise ApiError(404, "not_found", "no return for this order")
    row = rows[0]
    return ReturnOut(id=row.id, order_id=row.order_id, status=row.status, reason=row.reason)
