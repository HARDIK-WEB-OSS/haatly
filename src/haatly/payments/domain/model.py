import hashlib
import hmac
from collections.abc import Mapping
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

MAX_SIGNATURE_LENGTH = 128
PROVIDER_ID = r"^[A-Za-z0-9_]{1,64}$"


class PaymentStatus(StrEnum):
    AWAITING_PROVIDER_ORDER = "awaiting_provider_order"
    AWAITING_PAYMENT = "awaiting_payment"
    CAPTURED = "captured"
    FAILED = "failed"


class RefundStatus(StrEnum):
    REQUESTED = "requested"
    SUBMITTED = "submitted"
    PROCESSED = "processed"
    FAILED = "failed"


OPEN_REFUNDS = frozenset({RefundStatus.REQUESTED, RefundStatus.SUBMITTED})


def hex_hmac(secret: str, message: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def signature_valid(body: bytes, signature: str | None, secret: str) -> bool:
    if not secret or signature is None or not 0 < len(signature) <= MAX_SIGNATURE_LENGTH:
        return False
    return hmac.compare_digest(hex_hmac(secret, body), signature)


def checkout_signature_valid(
    provider_order_id: str, provider_payment_id: str, signature: str, key_secret: str
) -> bool:
    message = f"{provider_order_id}|{provider_payment_id}".encode()
    return signature_valid(message, signature, key_secret)


class Lenient(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class PaymentEntity(Lenient):
    id: str = Field(pattern=PROVIDER_ID)
    amount: int = Field(gt=0, strict=True)
    currency: Literal["INR"]
    status: str = Field(max_length=32)
    order_id: str | None = Field(default=None, pattern=PROVIDER_ID)


class RefundEntity(Lenient):
    id: str = Field(pattern=PROVIDER_ID)
    payment_id: str = Field(pattern=PROVIDER_ID)
    amount: int = Field(gt=0, strict=True)
    status: str = Field(max_length=32)
    receipt: str | None = Field(default=None, max_length=64)


class PaymentWrap(Lenient):
    entity: PaymentEntity


class RefundWrap(Lenient):
    entity: RefundEntity


class PaymentPayload(Lenient):
    payment: PaymentWrap


class RefundPayload(Lenient):
    refund: RefundWrap


class PaymentCaptured(Lenient):
    event: Literal["payment.captured", "order.paid"]
    payload: PaymentPayload


class PaymentFailed(Lenient):
    event: Literal["payment.failed"]
    payload: PaymentPayload


class RefundSettled(Lenient):
    event: Literal["refund.processed", "refund.failed"]
    payload: RefundPayload


type WebhookEvent = Annotated[
    PaymentCaptured | PaymentFailed | RefundSettled, Field(discriminator="event")
]
EVENTS: TypeAdapter[WebhookEvent] = TypeAdapter(WebhookEvent)
KNOWN_EVENTS = frozenset(
    {"payment.captured", "order.paid", "payment.failed", "refund.processed", "refund.failed"}
)


def parse_event(raw: Mapping[str, object]) -> WebhookEvent | None:
    if raw.get("event") not in KNOWN_EVENTS:
        return None
    return EVENTS.validate_python(raw)
