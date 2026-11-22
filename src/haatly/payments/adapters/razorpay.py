import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

import httpx

from haatly.payments.app.ports import (
    ProviderOrder,
    ProviderPayment,
    ProviderRefund,
    ProviderRejectedError,
    ProviderUnavailableError,
)

CURRENCY = "INR"
REFUND_IDEMPOTENCY_HEADER = "X-Refund-Idempotency"
SERVER_ERROR = 500
PAGE = 100
PROVIDER_ID = re.compile(r"[A-Za-z0-9_]{1,64}")


def path_id(value: str) -> str:
    if PROVIDER_ID.fullmatch(value) is None:
        raise ProviderRejectedError("invalid_id")
    return value


def order_of(body: Mapping[str, Any]) -> ProviderOrder:
    return ProviderOrder(
        id=str(body["id"]),
        receipt=str(body.get("receipt") or ""),
        amount_paise=int(body["amount"]),
        status=str(body["status"]),
    )


def payment_of(body: Mapping[str, Any]) -> ProviderPayment:
    return ProviderPayment(
        id=str(body["id"]),
        order_id=str(body.get("order_id") or ""),
        amount_paise=int(body["amount"]),
        status=str(body["status"]),
    )


def refund_of(body: Mapping[str, Any]) -> ProviderRefund:
    receipt = body.get("receipt")
    return ProviderRefund(
        id=str(body["id"]),
        payment_id=str(body["payment_id"]),
        amount_paise=int(body["amount"]),
        status=str(body["status"]),
        receipt=None if receipt is None else str(receipt),
    )


def error_code(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return f"http_{response.status_code}"
    error = body.get("error") if isinstance(body, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    return str(code)[:64] if code else f"http_{response.status_code}"


class RazorpayHttp:
    def __init__(self, client: httpx.AsyncClient, key_id: str) -> None:
        self.client = client
        self._key_id = key_id

    @property
    def key_id(self) -> str:
        return self._key_id

    async def send(
        self,
        method: str,
        path: str,
        *,
        json: Mapping[str, Any] | None = None,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        try:
            response = await self.client.request(
                method, path, json=json, params=params, headers=headers
            )
        except httpx.HTTPError as error:
            raise ProviderUnavailableError(type(error).__name__) from error
        if response.status_code >= SERVER_ERROR:
            raise ProviderUnavailableError(f"http_{response.status_code}")
        if response.is_error:
            raise ProviderRejectedError(error_code(response))
        return response.json()

    async def create_order(self, amount_paise: int, receipt: str) -> ProviderOrder:
        body = {"amount": amount_paise, "currency": CURRENCY, "receipt": receipt}
        return order_of(await self.send("POST", "/v1/orders", json=body))

    async def order_by_receipt(self, receipt: str) -> ProviderOrder | None:
        found = await self.send("GET", "/v1/orders", params={"receipt": receipt})
        items = [order_of(item) for item in found.get("items", [])]
        return next((order for order in items if order.receipt == receipt), None)

    async def order_payments(self, provider_order_id: str) -> Sequence[ProviderPayment]:
        found = await self.send("GET", f"/v1/orders/{path_id(provider_order_id)}/payments")
        return [payment_of(item) for item in found.get("items", [])]

    async def create_refund(
        self, provider_payment_id: str, amount_paise: int, refund_id: str
    ) -> ProviderRefund:
        body = {"amount": amount_paise, "speed": "normal", "receipt": refund_id}
        return refund_of(
            await self.send(
                "POST",
                f"/v1/payments/{path_id(provider_payment_id)}/refund",
                json=body,
                headers={REFUND_IDEMPOTENCY_HEADER: refund_id},
            )
        )

    async def payments_between(self, start: datetime, end: datetime) -> Sequence[ProviderPayment]:
        return await payments_in(self, start, end)

    async def payment_refunds(self, provider_payment_id: str) -> Sequence[ProviderRefund]:
        found = await self.send(
            "GET", f"/v1/payments/{path_id(provider_payment_id)}/refunds", params={"count": "100"}
        )
        return [refund_of(item) for item in found.get("items", [])]


async def payments_in(
    adapter: "RazorpayHttp", start: datetime, end: datetime
) -> list[ProviderPayment]:
    found: list[ProviderPayment] = []
    while True:
        params = {
            "from": str(int(start.timestamp())),
            "to": str(int(end.timestamp())),
            "count": str(PAGE),
            "skip": str(len(found)),
        }
        page = await adapter.send("GET", "/v1/payments", params=params)
        items = [payment_of(item) for item in page.get("items", [])]
        found += items
        if len(items) < PAGE:
            return found


def razorpay_client(
    base_url: str,
    key_id: str,
    key_secret: str,
    timeout: float,
    transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=base_url,
        auth=httpx.BasicAuth(key_id, key_secret),
        timeout=timeout,
        transport=transport,
    )
