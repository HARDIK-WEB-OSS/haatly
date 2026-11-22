from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol, Self

from haatly.ledger.kernel import Balance
from haatly.payments.kernel import (
    PaymentProvider,
    ProviderRefund,
    Refunds,
    RefundStatus,
    found,
    seller_payable,
)
from haatly.payouts.kernel import PayoutsUnitOfWork
from haatly.platform.kernel import SYSTEM, Clock, Job, PeriodicTask, TenantContext
from haatly.reconciliation.domain.model import (
    Mismatch,
    MismatchKind,
    Report,
    expected_payable,
)

RECONCILE_JOB = "reconciliation.daily"
WINDOW = timedelta(days=2)
STUCK_AFTER = timedelta(minutes=30)
BATCH = 500
CAPTURED = "captured"
SETTLED = frozenset({"processed", "failed"})
KINDS = {True: MismatchKind.MISSING_CAPTURE, False: MismatchKind.AMOUNT_MISMATCH}


class ExceptionRepository(Protocol):
    async def record(self, mismatch: Mismatch, now: datetime) -> None: ...

    async def resolve_unseen(self, seen: Sequence[tuple[str, str]], now: datetime) -> None: ...

    async def open(self, limit: int) -> Sequence[Mismatch]: ...


class ReconciliationUnitOfWork(PayoutsUnitOfWork, Protocol):
    @property
    def exceptions(self) -> ExceptionRepository: ...

    async def __aenter__(self) -> Self: ...


class ReconciliationUnitOfWorkFactory(Protocol):
    def __call__(self, context: TenantContext) -> ReconciliationUnitOfWork: ...


class BalanceReader(Protocol):
    async def lookup_balances(self, ids: Sequence[int]) -> list[Balance]: ...


def reconcile_task(every: timedelta) -> PeriodicTask:
    return PeriodicTask(name=RECONCILE_JOB, every=every, kind=RECONCILE_JOB)


def held_balance(balance: Balance | None) -> int:
    if balance is None:
        return 0
    return balance.credits_posted - balance.debits_posted - balance.debits_pending


@dataclass
class Reconciliation:
    uow_factory: ReconciliationUnitOfWorkFactory
    provider: PaymentProvider
    balances: BalanceReader
    refunds: Refunds
    clock: Clock

    async def run(self, _: Job) -> None:
        await self.reconcile()

    async def reconcile(self) -> Report:
        now = self.clock.now()
        settled = await self.settle_stuck_refunds(now)
        captures, checked = await self.provider_captures(now)
        payables, stores = await self.ledger_payables()
        found_all = (*captures, *payables)
        async with self.uow_factory(SYSTEM) as uow:
            for mismatch in found_all:
                await uow.exceptions.record(mismatch, now)
            await uow.exceptions.resolve_unseen([m.key for m in found_all], now)
        return Report(found_all, settled, checked, stores)

    async def settle_stuck_refunds(self, now: datetime) -> int:
        async with self.uow_factory(SYSTEM) as uow:
            stuck = await uow.refunds.submitted_before(now - STUCK_AFTER, BATCH)
            payments = [found(await uow.payments.get(refund.payment_id)) for refund in stuck]
        settled = 0
        for refund, payment in zip(stuck, payments, strict=True):
            known = await self.provider.payment_refunds(found(payment.provider_payment_id))
            match = [r for r in known if r.receipt == str(refund.id) and r.status in SETTLED]
            for provider_refund in match:
                adopted = ProviderRefund(
                    provider_refund.id,
                    provider_refund.payment_id,
                    provider_refund.amount_paise,
                    provider_refund.status,
                    str(refund.id),
                )
                settled += await self.refunds.settle_from_provider(adopted)
        return settled

    async def provider_captures(self, now: datetime) -> tuple[list[Mismatch], int]:
        seen = await self.provider.payments_between(now - WINDOW, now)
        captured = [payment for payment in seen if payment.status == CAPTURED]
        mismatches = []
        async with self.uow_factory(SYSTEM) as uow:
            for payment in captured:
                ours = await uow.payments.by_provider_payment(payment.id)
                recorded = None if ours is None else ours.captured_paise
                if recorded == payment.amount_paise:
                    continue
                kind = (
                    MismatchKind.MISSING_CAPTURE if ours is None else MismatchKind.AMOUNT_MISMATCH
                )
                details = {"provider_order_id": payment.order_id}
                mismatches.append(
                    Mismatch(kind, payment.id, payment.amount_paise, recorded or 0, details)
                )
        return mismatches, len(captured)

    async def ledger_payables(self) -> tuple[list[Mismatch], int]:
        expected: dict[str, int] = {}
        async with self.uow_factory(SYSTEM) as uow:
            stores = await uow.payments.stores_with_captures(BATCH)
            for store_id in stores:
                captures, refunds = [], []
                for payment in await uow.payments.captured_for_store(store_id):
                    captures.append((payment.captured_paise or 0, payment.fee_paise or 0))
                    refunds += [
                        (refund.amount_paise, refund.fee_paise or 0)
                        for refund in await uow.refunds.for_payment(payment.id)
                        if refund.status is RefundStatus.PROCESSED
                    ]
                paid_out = await uow.payouts.held_for_store(store_id)
                expected[str(store_id)] = expected_payable(captures, refunds, paid_out)
        accounts = {seller_payable(store_id).id: str(store_id) for store_id in stores}
        found_balances = {
            accounts[balance.account_id]: balance
            for balance in await self.balances.lookup_balances(list(accounts))
        }
        mismatches = [
            Mismatch(MismatchKind.LEDGER_MISMATCH, store, amount, actual)
            for store, amount in expected.items()
            if (actual := held_balance(found_balances.get(store))) != amount
        ]
        return mismatches, len(stores)
