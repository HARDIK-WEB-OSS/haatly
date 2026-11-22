from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum


class MismatchKind(StrEnum):
    MISSING_CAPTURE = "missing_capture"
    AMOUNT_MISMATCH = "amount_mismatch"
    LEDGER_MISMATCH = "ledger_mismatch"


@dataclass(frozen=True)
class Mismatch:
    kind: MismatchKind
    reference: str
    expected_paise: int
    actual_paise: int
    details: dict[str, str] = field(default_factory=dict)

    @property
    def key(self) -> tuple[str, str]:
        return self.kind.value, self.reference

    @property
    def unexplained_paise(self) -> int:
        return abs(self.expected_paise - self.actual_paise)


@dataclass(frozen=True)
class Report:
    mismatches: tuple[Mismatch, ...]
    settled_refunds: int
    checked_payments: int
    checked_stores: int

    @property
    def unexplained_paise(self) -> int:
        return unexplained(self.mismatches)


def unexplained(mismatches: Iterable[Mismatch]) -> int:
    return sum(mismatch.unexplained_paise for mismatch in mismatches)


def expected_payable(
    captures: Iterable[tuple[int, int]], refunds: Iterable[tuple[int, int]], paid_out: int
) -> int:
    kept = sum(gross - fee for gross, fee in captures)
    returned = sum(amount - fee for amount, fee in refunds)
    return kept - returned - paid_out
