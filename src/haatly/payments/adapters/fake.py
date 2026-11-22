import secrets
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

from haatly.payments.app.ports import (
    ProviderOrder,
    ProviderPayment,
    ProviderRefund,
    ProviderRejectedError,
    ProviderUnavailableError,
)


def fake_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(7)}"


@dataclass
class FakeRazorpay:
    key_id: str = "rzp_test_fake"
    unavailable: bool = False
    refunds_settle_at_once: bool = True
    orders: dict[str, ProviderOrder] = field(default_factory=dict)
    payments: dict[str, ProviderPayment] = field(default_factory=dict)
    refunds: dict[str, ProviderRefund] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)

    def check(self, call: str) -> None:
        self.calls.append(call)
        if self.unavailable:
            raise ProviderUnavailableError("fake outage")

    async def create_order(self, amount_paise: int, receipt: str) -> ProviderOrder:
        self.check("create_order")
        if any(order.receipt == receipt for order in self.orders.values()):
            raise ProviderRejectedError("BAD_REQUEST_ERROR")
        order = ProviderOrder(fake_id("order"), receipt, amount_paise, "created")
        self.orders[order.id] = order
        return order

    async def order_by_receipt(self, receipt: str) -> ProviderOrder | None:
        self.check("order_by_receipt")
        return next((o for o in self.orders.values() if o.receipt == receipt), None)

    async def order_payments(self, provider_order_id: str) -> Sequence[ProviderPayment]:
        self.check("order_payments")
        return [p for p in self.payments.values() if p.order_id == provider_order_id]

    async def create_refund(
        self, provider_payment_id: str, amount_paise: int, refund_id: str
    ) -> ProviderRefund:
        self.check("create_refund")
        if any(r.receipt == refund_id for r in self.refunds.values()):
            raise ProviderRejectedError("BAD_REQUEST_ERROR")
        status = "processed" if self.refunds_settle_at_once else "pending"
        refund = ProviderRefund(
            fake_id("rfnd"), provider_payment_id, amount_paise, status, refund_id
        )
        self.refunds[refund.id] = refund
        return refund

    async def payment_refunds(self, provider_payment_id: str) -> Sequence[ProviderRefund]:
        self.check("payment_refunds")
        return [r for r in self.refunds.values() if r.payment_id == provider_payment_id]

    async def payments_between(self, start: datetime, end: datetime) -> Sequence[ProviderPayment]:
        self.check("payments_between")
        return list(self.payments.values())

    def pay(self, provider_order_id: str, amount_paise: int | None = None) -> ProviderPayment:
        order = self.orders[provider_order_id]
        amount = order.amount_paise if amount_paise is None else amount_paise
        payment = ProviderPayment(fake_id("pay"), order.id, amount, "captured")
        self.payments[payment.id] = payment
        return payment
