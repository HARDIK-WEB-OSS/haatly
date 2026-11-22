from haatly.reconciliation.domain.model import (
    Mismatch,
    MismatchKind,
    Report,
    expected_payable,
    unexplained,
)


def test_unexplained_paise_counts_every_difference_once() -> None:
    found = (
        Mismatch(MismatchKind.MISSING_CAPTURE, "pay_1", 500, 0),
        Mismatch(MismatchKind.LEDGER_MISMATCH, "store", 100, 130),
    )
    assert unexplained(found) == 530
    assert Report(found, 0, 2, 1).unexplained_paise == 530
    assert found[0].key == ("missing_capture", "pay_1")


def test_the_expected_payable_is_kept_minus_refunded_minus_paid_out() -> None:
    assert expected_payable([(1000, 25), (500, 12)], [(300, 7)], 400) == (975 + 488) - 293 - 400
    assert expected_payable([], [], 0) == 0
