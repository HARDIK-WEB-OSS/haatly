import hashlib
import json
from dataclasses import dataclass
from enum import StrEnum
from typing import cast
from uuid import UUID

from pydantic import ValidationError

from haatly.payments.app.captures import Captures
from haatly.payments.app.ports import InboxEntry, PaymentsUnitOfWorkFactory, ProviderRefund
from haatly.payments.app.refunds import Refunds
from haatly.payments.domain.model import (
    PaymentCaptured,
    RefundSettled,
    WebhookEvent,
    parse_event,
    signature_valid,
)
from haatly.platform.kernel import SYSTEM, Clock, IdSource, Job, JsonObject, NewJob, enqueue_job

PROCESS_WEBHOOK_JOB = "payments.process_webhook"
MAX_EVENT_KEY_LENGTH = 128
MAX_ERROR_LENGTH = 1000


class InvalidSignatureError(PermissionError):
    pass


class MalformedWebhookError(ValueError):
    pass


class InboxStatus(StrEnum):
    RECEIVED = "received"
    PROCESSED = "processed"
    IGNORED = "ignored"
    DEAD_LETTERED = "dead_lettered"


def event_key_of(body: bytes, event_id: str | None) -> str:
    if event_id and 0 < len(event_id) <= MAX_EVENT_KEY_LENGTH and event_id.isprintable():
        return f"id:{event_id}"
    return f"sha256:{hashlib.sha256(body).hexdigest()}"


def decoded(body: bytes) -> JsonObject:
    try:
        value = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise MalformedWebhookError from error
    if not isinstance(value, dict):
        raise MalformedWebhookError
    return cast(JsonObject, value)


@dataclass
class WebhookInbox:
    uow_factory: PaymentsUnitOfWorkFactory
    ids: IdSource
    clock: Clock
    secret: str

    async def receive(self, body: bytes, signature: str | None, event_id: str | None) -> bool:
        if not signature_valid(body, signature, self.secret):
            raise InvalidSignatureError
        payload = decoded(body)
        entry = InboxEntry(self.ids.new_id(), event_key_of(body, event_id), payload, "received")
        async with self.uow_factory(SYSTEM) as uow:
            if not await uow.inbox.add(entry, self.clock.now()):
                return False
            job = NewJob(
                kind=PROCESS_WEBHOOK_JOB,
                payload={"inbox_id": str(entry.id)},
                dedupe_key=f"{PROCESS_WEBHOOK_JOB}:{entry.id}",
            )
            await enqueue_job(uow, self.ids, self.clock, job)
        return True


@dataclass
class WebhookWorker:
    uow_factory: PaymentsUnitOfWorkFactory
    captures: Captures
    refunds: Refunds
    clock: Clock

    async def process(self, job: Job) -> None:
        entry_id = UUID(str(job.payload["inbox_id"]))
        async with self.uow_factory(SYSTEM) as uow:
            entry = await uow.inbox.get(entry_id)
        if entry is None or entry.status != InboxStatus.RECEIVED:
            return
        event_type = str(entry.payload.get("event"))[:64]
        try:
            event = parse_event(entry.payload)
        except ValidationError as error:
            await self.mark(entry_id, InboxStatus.DEAD_LETTERED, event_type, str(error))
            return
        if event is None:
            await self.mark(entry_id, InboxStatus.IGNORED, event_type, None)
            return
        await self.dispatch(event)
        await self.mark(entry_id, InboxStatus.PROCESSED, event_type, None)

    async def dispatch(self, event: WebhookEvent) -> None:
        if isinstance(event, PaymentCaptured):
            payment = event.payload.payment.entity
            if payment.order_id is not None:
                await self.captures.record(payment.order_id, payment.id, payment.amount)
        elif isinstance(event, RefundSettled):
            refund = event.payload.refund.entity
            outcome = "processed" if event.event == "refund.processed" else "failed"
            await self.refunds.settle_from_provider(
                ProviderRefund(refund.id, refund.payment_id, refund.amount, outcome, refund.receipt)
            )

    async def mark(
        self, entry_id: UUID, status: InboxStatus, event_type: str, error: str | None
    ) -> None:
        async with self.uow_factory(SYSTEM) as uow:
            trimmed = None if error is None else error[:MAX_ERROR_LENGTH]
            await uow.inbox.mark(entry_id, status.value, event_type, trimmed, self.clock.now())
