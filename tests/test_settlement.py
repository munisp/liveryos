"""Ride settlement rule: settled only when fully billed and every invoice is paid."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "apps" / "livery_core"))

from livery_core.dispatch.settlement import is_settled  # noqa: E402


def inv(outstanding, is_return=0):
    return {"outstanding_amount": outstanding, "is_return": is_return}


def test_paid_invoice_settles():
    assert is_settled(100, [inv(0)])


def test_unpaid_or_part_paid_does_not():
    assert not is_settled(100, [inv(45000)])
    assert not is_settled(100, [inv(0), inv(1000)])


def test_not_fully_billed_does_not():
    assert not is_settled(50, [inv(0)])


def test_no_invoice_does_not():
    assert not is_settled(100, [])


def test_credit_note_is_ignored_itself():
    # the original's outstanding already reflects the credit note
    assert is_settled(100, [inv(0), inv(-45000, is_return=1)])
    assert not is_settled(100, [inv(-45000, is_return=1)])


def test_rounding_dust_counts_as_paid():
    assert is_settled(100, [inv(0.001)])
