import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from uuid import UUID

import httpx

from haatly.payouts.app.ports import ProviderPayout

LINKED_ACCOUNT = re.compile(r"acc_[A-Za-z0-9]{1,40}")
TRANSFER_STATUS = {"processed": "paid", "failed": "failed", "reversed": "failed"}


class PayoutRefusedError(RuntimeError):
    pass


@dataclass
class SimulatedPayouts:
    fail_next: bool = False
    submitted: list[tuple[UUID, UUID, int]] = field(default_factory=list)

    async def submit(self, payout_id: UUID, store_id: UUID, amount_paise: int) -> ProviderPayout:
        self.submitted.append((payout_id, store_id, amount_paise))
        status = "failed" if self.fail_next else "paid"
        self.fail_next = False
        return ProviderPayout(f"sim_{secrets.token_hex(6)}", status)


class RazorpayRoute:
    def __init__(self, client: httpx.AsyncClient, linked_account: Callable[[UUID], str]) -> None:
        self.client = client
        self.linked_account = linked_account

    async def submit(self, payout_id: UUID, store_id: UUID, amount_paise: int) -> ProviderPayout:
        account = self.linked_account(store_id)
        if LINKED_ACCOUNT.fullmatch(account) is None:
            raise PayoutRefusedError("the store has no valid linked account")
        body = {
            "account": account,
            "amount": amount_paise,
            "currency": "INR",
            "notes": {"payout_id": str(payout_id)},
        }
        try:
            response = await self.client.post("/v1/transfers", json=body)
        except httpx.HTTPError as error:
            raise PayoutRefusedError(type(error).__name__) from error
        if response.is_error:
            raise PayoutRefusedError(f"http_{response.status_code}")
        found = response.json()
        return ProviderPayout(
            str(found["id"]), TRANSFER_STATUS.get(str(found["status"]), "pending")
        )
