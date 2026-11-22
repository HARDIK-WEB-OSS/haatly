from collections.abc import Sequence
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from uuid import UUID

from haatly.ledger.kernel import (
    Ledger,
    NewIntent,
    TransferKind,
    TransferSpec,
    derive_id,
    posting_of,
    voiding_of,
)
from haatly.payments.kernel import AccountCode, platform_account, seller_payable

HOLD_KIND = "payouts.hold"
CONFIRM_KIND = "payouts.confirm"
FAIL_KIND = "payouts.fail"
ROUTE_KIND = "payouts.route"


class InvalidPayoutError(ValueError):
    pass


class PayoutCode(IntEnum):
    HOLD = 46
    TO_BANK = 47
    ROUTE = 48


class PayoutStatus(StrEnum):
    CREATED = "created"
    SUBMITTED = "submitted"
    PAID = "paid"
    FAILED = "failed"
    EMPTY = "empty"


@dataclass(frozen=True)
class OrderEarning:
    order_id: UUID
    amount_paise: int


def earning_of(
    order_id: UUID, gross: int, fee: int, refunds: Sequence[tuple[int, int]]
) -> OrderEarning:
    if not 0 <= fee <= gross or sum(amount for amount, _ in refunds) > gross:
        raise InvalidPayoutError("the order's money does not add up")
    kept = (gross - fee) - sum(amount - part for amount, part in refunds)
    if kept < 0:
        raise InvalidPayoutError("the refunds took more than the seller kept")
    return OrderEarning(order_id, kept)


def pending_transfer(payout_id: UUID, store_id: UUID, amount: int) -> TransferSpec:
    if amount <= 0:
        raise InvalidPayoutError("a payout moves money")
    return TransferSpec(
        derive_id(payout_id, HOLD_KIND),
        seller_payable(store_id).id,
        platform_account(AccountCode.PAYOUTS_IN_TRANSIT).id,
        amount,
        Ledger.INR,
        PayoutCode.HOLD,
        TransferKind.PENDING,
    )


def hold_intent(payout_id: UUID, store_id: UUID, amount: int) -> NewIntent:
    accounts = (seller_payable(store_id), platform_account(AccountCode.PAYOUTS_IN_TRANSIT))
    return NewIntent(
        HOLD_KIND, payout_id, (pending_transfer(payout_id, store_id, amount),), accounts
    )


def confirm_intent(confirm_id: UUID, payout_id: UUID, store_id: UUID, amount: int) -> NewIntent:
    pending = pending_transfer(payout_id, store_id, amount)
    transit = platform_account(AccountCode.PAYOUTS_IN_TRANSIT)
    bank = platform_account(AccountCode.BANK)
    to_bank = TransferSpec(
        derive_id(confirm_id, "payouts.to_bank"),
        transit.id,
        bank.id,
        amount,
        Ledger.INR,
        PayoutCode.TO_BANK,
    )
    posted = posting_of(pending, derive_id(confirm_id, CONFIRM_KIND))
    return NewIntent(CONFIRM_KIND, confirm_id, (posted, to_bank), (transit, bank))


def fail_intent(fail_id: UUID, payout_id: UUID, store_id: UUID, amount: int) -> NewIntent:
    pending = pending_transfer(payout_id, store_id, amount)
    return NewIntent(FAIL_KIND, fail_id, (voiding_of(pending, derive_id(fail_id, FAIL_KIND)),))


def route_intent(payout_id: UUID, store_id: UUID, amount: int) -> NewIntent:
    if amount <= 0:
        raise InvalidPayoutError("a payout moves money")
    payable = seller_payable(store_id)
    receivable = platform_account(AccountCode.GATEWAY_RECEIVABLE)
    transfer = TransferSpec(
        derive_id(payout_id, ROUTE_KIND),
        payable.id,
        receivable.id,
        amount,
        Ledger.INR,
        PayoutCode.ROUTE,
    )
    return NewIntent(ROUTE_KIND, payout_id, (transfer,), (payable, receivable))
