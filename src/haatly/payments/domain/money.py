from dataclasses import dataclass
from enum import IntEnum
from uuid import UUID

from haatly.ledger.kernel import (
    AccountFlag,
    AccountSpec,
    Ledger,
    NewIntent,
    TransferSpec,
    derive_id,
)

BPS_DENOMINATOR = 10_000
PLATFORM_ACCOUNTS_ID = UUID("01900000-0000-7000-8000-000000000001")
CAPTURE_KIND = "payments.capture"
REFUND_KIND = "payments.refund"
SETTLEMENT_KIND = "payments.settlement"


class InvalidMoneyError(ValueError):
    pass


class AccountCode(IntEnum):
    GATEWAY_RECEIVABLE = 10
    PLATFORM_REVENUE = 11
    GATEWAY_FEE_EXPENSE = 12
    BANK = 13
    PAYOUTS_IN_TRANSIT = 14
    SELLER_PAYABLE = 15


class TransferCode(IntEnum):
    CAPTURE_TO_SELLER = 40
    CAPTURE_FEE = 41
    REFUND_FROM_SELLER = 42
    REFUND_FEE = 43
    SETTLEMENT_NET = 44
    SETTLEMENT_FEE = 45


def platform_account(code: AccountCode) -> AccountSpec:
    return AccountSpec(
        derive_id(PLATFORM_ACCOUNTS_ID, f"money.{code.name.lower()}"), Ledger.INR, code
    )


def seller_payable(store_id: UUID) -> AccountSpec:
    return AccountSpec(
        derive_id(store_id, "money.seller_payable"),
        Ledger.INR,
        AccountCode.SELLER_PAYABLE,
        frozenset({AccountFlag.DEBITS_MUST_NOT_EXCEED_CREDITS}),
    )


def require_paise(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise InvalidMoneyError("an amount is a non-negative whole number of paise")
    return value


def fee_of(gross: int, fee_bps: int) -> int:
    require_paise(gross)
    if isinstance(fee_bps, bool) or not 0 <= fee_bps <= BPS_DENOMINATOR:
        raise InvalidMoneyError("a fee is 0 to 10000 basis points")
    return gross * fee_bps // BPS_DENOMINATOR


@dataclass(frozen=True)
class RefundSplit:
    seller: int
    fee: int


def refund_split(
    gross: int, fee: int, refunded: int, fee_refunded: int, amount: int
) -> RefundSplit:
    for value in (gross, fee, refunded, fee_refunded, amount):
        require_paise(value)
    if amount == 0 or refunded + amount > gross:
        raise InvalidMoneyError("a refund is positive and never exceeds what is left")
    part = (refunded + amount) * fee // gross - fee_refunded
    if not 0 <= part <= amount:
        raise InvalidMoneyError("the fee already refunded does not match the refunds")
    return RefundSplit(seller=amount - part, fee=part)


def legs(
    reference: UUID,
    kind: str,
    moves: tuple[tuple[AccountSpec, AccountSpec, int, TransferCode], ...],
) -> NewIntent:
    transfers = tuple(
        TransferSpec(
            derive_id(reference, f"{kind}.{position}"),
            debit.id,
            credit.id,
            amount,
            Ledger.INR,
            code,
        )
        for position, (debit, credit, amount, code) in enumerate(moves)
        if amount > 0
    )
    if not transfers:
        raise InvalidMoneyError("an intent moves some money")
    accounts = {spec.id: spec for debit, credit, _, _ in moves for spec in (debit, credit)}
    return NewIntent(kind, reference, transfers, tuple(accounts.values()))


def capture_intent(payment_id: UUID, store_id: UUID, gross: int, fee: int) -> NewIntent:
    receivable = platform_account(AccountCode.GATEWAY_RECEIVABLE)
    revenue = platform_account(AccountCode.PLATFORM_REVENUE)
    payable = seller_payable(store_id)
    return legs(
        payment_id,
        CAPTURE_KIND,
        (
            (receivable, payable, gross - fee, TransferCode.CAPTURE_TO_SELLER),
            (receivable, revenue, fee, TransferCode.CAPTURE_FEE),
        ),
    )


def refund_intent(refund_id: UUID, store_id: UUID, split: RefundSplit) -> NewIntent:
    receivable = platform_account(AccountCode.GATEWAY_RECEIVABLE)
    revenue = platform_account(AccountCode.PLATFORM_REVENUE)
    payable = seller_payable(store_id)
    return legs(
        refund_id,
        REFUND_KIND,
        (
            (payable, receivable, split.seller, TransferCode.REFUND_FROM_SELLER),
            (revenue, receivable, split.fee, TransferCode.REFUND_FEE),
        ),
    )


def settlement_intent(settlement_id: UUID, net: int, gateway_fee: int) -> NewIntent:
    receivable = platform_account(AccountCode.GATEWAY_RECEIVABLE)
    return legs(
        settlement_id,
        SETTLEMENT_KIND,
        (
            (
                platform_account(AccountCode.BANK),
                receivable,
                require_paise(net),
                TransferCode.SETTLEMENT_NET,
            ),
            (
                platform_account(AccountCode.GATEWAY_FEE_EXPENSE),
                receivable,
                require_paise(gateway_fee),
                TransferCode.SETTLEMENT_FEE,
            ),
        ),
    )
