import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from haatly.payments.domain.model import (
    PaymentCaptured,
    PaymentFailed,
    RefundSettled,
    checkout_signature_valid,
    hex_hmac,
    parse_event,
    signature_valid,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
SECRET = "whsec_test_0123456789"


def fixture(name: str) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return loaded


def test_a_signature_over_the_exact_bytes_is_valid() -> None:
    body = (FIXTURES / "payment_captured.json").read_bytes()
    assert signature_valid(body, hex_hmac(SECRET, body), SECRET)


@pytest.mark.parametrize(
    "signature",
    [None, "", "0" * 64, "x" * 129, hex_hmac("another-secret", b"{}")],
)
def test_other_signatures_are_refused(signature: str | None) -> None:
    assert not signature_valid(b"{}", signature, SECRET)


def test_one_changed_byte_breaks_the_signature() -> None:
    body = (FIXTURES / "payment_captured.json").read_bytes()
    signature = hex_hmac(SECRET, body)
    assert not signature_valid(body.replace(b"100", b"101", 1), signature, SECRET)


def test_an_empty_secret_refuses_everything() -> None:
    assert not signature_valid(b"{}", hex_hmac("", b"{}"), "")


def test_the_checkout_signature_covers_order_and_payment() -> None:
    signature = hex_hmac("key-secret", b"order_1|pay_1")
    assert checkout_signature_valid("order_1", "pay_1", signature, "key-secret")
    assert not checkout_signature_valid("order_1", "pay_2", signature, "key-secret")


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("payment_captured.json", PaymentCaptured),
        ("order_paid.json", PaymentCaptured),
        ("payment_failed.json", PaymentFailed),
        ("refund_processed.json", RefundSettled),
        ("refund_failed.json", RefundSettled),
    ],
)
def test_each_known_event_parses_into_its_type(name: str, kind: type) -> None:
    assert isinstance(parse_event(fixture(name)), kind)


def test_a_captured_payment_carries_its_order_and_amount() -> None:
    event = parse_event(fixture("payment_captured.json"))
    assert isinstance(event, PaymentCaptured)
    assert event.payload.payment.entity.order_id == "order_DESlLckIVRkHWj"
    assert event.payload.payment.entity.amount == 100


def test_unknown_events_are_not_parsed() -> None:
    assert parse_event(fixture("payment_authorized.json")) is None
    assert parse_event({"event": "subscription.charged"}) is None
    assert parse_event({}) is None


@pytest.mark.parametrize(
    "change",
    [
        lambda entity: entity.update(amount="100"),
        lambda entity: entity.update(amount=0),
        lambda entity: entity.update(currency="USD"),
        lambda entity: entity.update(id="pay_../../v1/refunds"),
        lambda entity: entity.update(order_id="order/x"),
        lambda entity: entity.pop("amount"),
    ],
)
def test_a_malformed_known_event_is_refused(change: Any) -> None:
    raw = fixture("payment_captured.json")
    change(raw["payload"]["payment"]["entity"])
    with pytest.raises(ValidationError):
        parse_event(raw)
