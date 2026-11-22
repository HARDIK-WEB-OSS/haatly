from typing import Any

import pytest
from pydantic import SecretStr, ValidationError

from haatly.payments.public import (
    FakeRazorpay,
    PaymentSettings,
    ProviderKind,
    ProviderRejectedError,
    ProviderUnavailableError,
)

GOOD: dict[str, Any] = {
    "environment": "production",
    "payments_provider": ProviderKind.RAZORPAY,
    "razorpay_key_id": SecretStr("rzp_live_x"),
    "razorpay_key_secret": SecretStr("secret"),
    "razorpay_webhook_secret": SecretStr("whsec"),
}


def test_production_accepts_razorpay_with_three_secrets() -> None:
    assert PaymentSettings(_env_file=None, **GOOD).payments_provider is ProviderKind.RAZORPAY


@pytest.mark.parametrize(
    "change",
    [
        {"payments_provider": ProviderKind.FAKE},
        {"razorpay_key_id": SecretStr("")},
        {"razorpay_webhook_secret": SecretStr("")},
        {"razorpay_base_url": "http://api.razorpay.com"},
        {"order_hold_seconds": 0},
        {"order_hold_seconds": 3601},
    ],
)
def test_production_refuses_unsafe_payment_settings(change: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match=r"production|Razorpay|https|hold"):
        PaymentSettings(_env_file=None, **(GOOD | change))


def test_development_allows_the_fake() -> None:
    settings = PaymentSettings(_env_file=None, environment="development")
    assert settings.payments_provider is ProviderKind.FAKE


@pytest.mark.anyio
async def test_the_fake_refuses_a_repeated_receipt_and_refund() -> None:
    fake = FakeRazorpay()
    order = await fake.create_order(100, "r1")
    with pytest.raises(ProviderRejectedError):
        await fake.create_order(100, "r1")
    payment = fake.pay(order.id, 90)
    assert payment.amount_paise == 90
    assert await fake.order_payments(order.id) == [payment]
    await fake.create_refund(payment.id, 90, "f1")
    with pytest.raises(ProviderRejectedError):
        await fake.create_refund(payment.id, 90, "f1")
    assert [r.receipt for r in await fake.payment_refunds(payment.id)] == ["f1"]
    assert await fake.order_by_receipt("r1") == order
    assert await fake.order_by_receipt("r2") is None


@pytest.mark.anyio
async def test_the_fake_can_be_down() -> None:
    fake = FakeRazorpay(unavailable=True)
    with pytest.raises(ProviderUnavailableError):
        await fake.create_order(100, "r1")
    assert fake.calls == ["create_order"]
