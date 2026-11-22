import base64
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from haatly.payments.public import (
    ProviderRejectedError,
    ProviderUnavailableError,
    RazorpayHttp,
    razorpay_client,
)

pytestmark = pytest.mark.anyio

RESPONSES: dict[str, Any] = json.loads(
    (Path(__file__).resolve().parents[1] / "fixtures" / "api_responses.json").read_text(
        encoding="utf-8"
    )
)
RECEIPT = "0190f7a2-0000-7000-8000-000000000001"
REFUND_ID = "0190f7a2-0000-7000-8000-000000000002"

type Handler = Callable[[httpx.Request], httpx.Response]


def adapter(handler: Handler) -> RazorpayHttp:
    client = razorpay_client(
        "https://api.razorpay.test", "rzp_test_key", "secret", 5.0, httpx.MockTransport(handler)
    )
    return RazorpayHttp(client, "rzp_test_key")


class Recorder:
    def __init__(self, status: int, body: Any) -> None:
        self.status = status
        self.body = body
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, json=self.body)

    @property
    def last(self) -> httpx.Request:
        return self.requests[-1]


async def test_create_order_sends_paise_inr_and_the_receipt_with_basic_auth() -> None:
    recorder = Recorder(200, RESPONSES["create_order"])
    order = await adapter(recorder).create_order(50_000, RECEIPT)
    assert order.id == "order_IluGWxBm9U8zJ8"
    assert order.amount_paise == 50_000
    assert order.receipt == RECEIPT
    assert recorder.last.method == "POST"
    assert recorder.last.url.path == "/v1/orders"
    assert json.loads(recorder.last.content) == {
        "amount": 50_000,
        "currency": "INR",
        "receipt": RECEIPT,
    }
    expected = base64.b64encode(b"rzp_test_key:secret").decode("ascii")
    assert recorder.last.headers["authorization"] == f"Basic {expected}"


async def test_order_by_receipt_filters_on_the_receipt() -> None:
    recorder = Recorder(200, RESPONSES["orders_by_receipt"])
    found = await adapter(recorder).order_by_receipt(RECEIPT)
    assert found is not None
    assert found.id == "order_IluGWxBm9U8zJ8"
    assert recorder.last.url.params["receipt"] == RECEIPT
    assert await adapter(recorder).order_by_receipt("another-receipt") is None
    empty = Recorder(200, RESPONSES["orders_by_receipt_empty"])
    assert await adapter(empty).order_by_receipt(RECEIPT) is None


async def test_order_payments_lists_every_attempt() -> None:
    recorder = Recorder(200, RESPONSES["order_payments"])
    payments = await adapter(recorder).order_payments("order_IluGWxBm9U8zJ8")
    assert [payment.status for payment in payments] == ["failed", "captured"]
    assert recorder.last.url.path == "/v1/orders/order_IluGWxBm9U8zJ8/payments"


async def test_create_refund_uses_the_refund_id_as_idempotency_key_and_receipt() -> None:
    recorder = Recorder(200, RESPONSES["create_refund"])
    refund = await adapter(recorder).create_refund("pay_29QQoUBi66xm2g", 50_000, REFUND_ID)
    assert refund.status == "processed"
    assert refund.receipt == REFUND_ID
    assert recorder.last.url.path == "/v1/payments/pay_29QQoUBi66xm2g/refund"
    assert recorder.last.headers["x-refund-idempotency"] == REFUND_ID
    assert json.loads(recorder.last.content) == {
        "amount": 50_000,
        "speed": "normal",
        "receipt": REFUND_ID,
    }


async def test_payment_refunds_lists_refunds() -> None:
    recorder = Recorder(200, RESPONSES["payment_refunds"])
    refunds = await adapter(recorder).payment_refunds("pay_29QQoUBi66xm2g")
    assert [refund.receipt for refund in refunds] == [REFUND_ID]


async def test_a_client_error_is_a_rejection_with_razorpays_code() -> None:
    recorder = Recorder(400, RESPONSES["error_bad_request"])
    with pytest.raises(ProviderRejectedError) as raised:
        await adapter(recorder).create_order(50_000, RECEIPT)
    assert raised.value.code == "BAD_REQUEST_ERROR"


async def test_a_client_error_without_a_json_body_is_still_a_rejection() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="nope")

    with pytest.raises(ProviderRejectedError) as raised:
        await adapter(handler).create_order(50_000, RECEIPT)
    assert raised.value.code == "http_401"


async def test_a_json_error_without_a_code_is_named_by_status() -> None:
    with pytest.raises(ProviderRejectedError) as raised:
        await adapter(Recorder(404, {"message": "x"})).order_payments("order_x")
    assert raised.value.code == "http_404"


async def test_a_server_error_means_unavailable() -> None:
    with pytest.raises(ProviderUnavailableError):
        await adapter(Recorder(503, {})).create_order(50_000, RECEIPT)


async def test_a_transport_failure_means_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out", request=request)

    with pytest.raises(ProviderUnavailableError):
        await adapter(handler).create_order(50_000, RECEIPT)


@pytest.mark.parametrize("bad", ["", "pay/../x", "pay x", "p" * 65])
async def test_ids_that_could_change_the_path_are_refused(bad: str) -> None:
    recorder = Recorder(200, {})
    provider = adapter(recorder)
    with pytest.raises(ProviderRejectedError):
        await provider.order_payments(bad)
    with pytest.raises(ProviderRejectedError):
        await provider.create_refund(bad, 1, REFUND_ID)
    with pytest.raises(ProviderRejectedError):
        await provider.payment_refunds(bad)
    assert recorder.requests == []


async def test_the_adapter_names_its_key_id() -> None:
    assert adapter(Recorder(200, {})).key_id == "rzp_test_key"
