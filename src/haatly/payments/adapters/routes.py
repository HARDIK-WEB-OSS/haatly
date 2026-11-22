from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field

from haatly.ordering.public import (
    CheckoutLine,
    Delivery,
    InvalidCheckoutError,
    LimitReachedError,
    NotAllowedToBuyError,
    OrderNotFoundError,
    OrderOut,
)
from haatly.payments.app.checkout import Checkout, CheckoutOutcome, CheckoutResult
from haatly.payments.app.desk import PaymentDesk
from haatly.payments.app.ports import Payment
from haatly.payments.app.webhooks import (
    InvalidSignatureError,
    MalformedWebhookError,
    WebhookInbox,
)
from haatly.platform.public import (
    ApiError,
    NonBlank,
    NulStripped,
    Outcome,
    TenantContext,
    bounded,
    idempotent,
)
from haatly.stores.public import UserContextDep

SIGNATURE_HEADER = "X-Razorpay-Signature"
EVENT_ID_HEADER = "x-razorpay-event-id"
WEBHOOK_PATH = "/webhooks/razorpay"
OUTCOME_STATUS = {
    CheckoutOutcome.PLACED: status.HTTP_201_CREATED,
    CheckoutOutcome.LEDGER_PENDING: 202,
}
EXAMPLE: dict[str, Any] = {
    "store_id": "{store_id}",
    "lines": [{"variant_id": "{variant_id}", "quantity": 1}],
    "delivery_address": "12 MG Road, Bengaluru",
    "delivery_pin": "560001",
}

Address = Annotated[str, NulStripped, bounded(500), NonBlank]
Pin = Annotated[str, Field(pattern=r"^[1-9][0-9]{5}$")]


class LineIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    variant_id: UUID
    quantity: Annotated[int, Field(ge=1, le=10, strict=True)]


class CheckoutIn(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [EXAMPLE]})

    store_id: UUID
    lines: Annotated[list[LineIn], Field(min_length=1, max_length=20)]
    delivery_address: Address
    delivery_pin: Pin


class PaymentOut(BaseModel):
    id: UUID
    status: str
    amount_paise: int
    provider_order_id: str | None
    key_id: str | None

    @classmethod
    def of(cls, payment: Payment, key_id: str) -> "PaymentOut":
        opened = payment.provider_order_id is not None
        return cls(
            id=payment.id,
            status=payment.status.value,
            amount_paise=payment.amount_paise,
            provider_order_id=payment.provider_order_id,
            key_id=key_id if opened else None,
        )


class CheckoutOut(BaseModel):
    order: OrderOut
    payment: PaymentOut


def checkout_of(request: Request) -> Checkout:
    checkout: Checkout = request.app.state.checkout
    return checkout


def payment_desk_of(request: Request) -> PaymentDesk:
    desk: PaymentDesk = request.app.state.payment_desk
    return desk


def inbox_of(request: Request) -> WebhookInbox:
    inbox: WebhookInbox = request.app.state.webhook_inbox
    return inbox


def outcome_of(result: CheckoutResult, key_id: str) -> Outcome:
    if result.outcome is CheckoutOutcome.OUT_OF_STOCK:
        raise ApiError(status.HTTP_409_CONFLICT, "out_of_stock", "not enough stock")
    body = CheckoutOut(
        order=OrderOut.of(result.order), payment=PaymentOut.of(result.payment, key_id)
    )
    return OUTCOME_STATUS[result.outcome], body.model_dump(mode="json")


async def run_checkout(checkout: Checkout, context: TenantContext, body: CheckoutIn) -> Outcome:
    try:
        lines = [CheckoutLine(line.variant_id, line.quantity) for line in body.lines]
        delivery = Delivery(body.delivery_address, body.delivery_pin)
        result = await checkout.start(context, body.store_id, lines, delivery)
    except (OrderNotFoundError, NotAllowedToBuyError) as error:
        raise ApiError(status.HTTP_404_NOT_FOUND, "not_found", "no such product") from error
    except LimitReachedError as error:
        raise ApiError(status.HTTP_409_CONFLICT, "limit_reached", str(error)) from error
    except InvalidCheckoutError as error:
        raise ApiError(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_checkout", str(error)
        ) from error
    return outcome_of(result, checkout.provider.key_id)


router = APIRouter()
RESPONSES: dict[int | str, dict[str, Any]] = {201: {"model": CheckoutOut}}


@router.post("/checkout", responses=RESPONSES)
async def checkout(request: Request, body: CheckoutIn, context: UserContextDep) -> Response:
    service = checkout_of(request)

    async def run() -> Outcome:
        return await run_checkout(service, context, body)

    return await idempotent(request, context, f"checkout:{context.user_id}", run)


@router.get("/orders/{order_id}/payment")
async def order_payment(
    order_id: UUID, context: UserContextDep, desk: Annotated[PaymentDesk, Depends(payment_desk_of)]
) -> PaymentOut:
    payment = await desk.for_order(context, order_id)
    if payment is None:
        raise ApiError(status.HTTP_404_NOT_FOUND, "not_found", "no such order")
    return PaymentOut.of(payment, desk.key_id)


@router.post(WEBHOOK_PATH, include_in_schema=False)
async def razorpay_webhook(request: Request) -> Response:
    body = await request.body()
    try:
        await inbox_of(request).receive(
            body, request.headers.get(SIGNATURE_HEADER), request.headers.get(EVENT_ID_HEADER)
        )
    except InvalidSignatureError as error:
        raise ApiError(
            status.HTTP_401_UNAUTHORIZED, "invalid_signature", "bad signature"
        ) from error
    except MalformedWebhookError as error:
        raise ApiError(status.HTTP_400_BAD_REQUEST, "malformed", "not a JSON object") from error
    return Response(status_code=status.HTTP_200_OK)
