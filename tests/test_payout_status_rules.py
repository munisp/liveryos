"""Desk saves of payouts follow the same status rules as the API."""
import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent
                       / "apps" / "livery_core"))

from livery_core.dispatch.doctype.livery_payout_batch.livery_payout_batch import (
    LiveryPayoutBatch, status_change_problem)
from livery_core.dispatch.doctype.livery_instant_payout.livery_instant_payout import (
    LiveryInstantPayout)
from livery_core.funds.payouts import LEGAL_TRANSITIONS
from livery_core.funds.instant_payouts import LEGAL_INSTANT_TRANSITIONS


def _batch(status, before=None, total=100):
    d = LiveryPayoutBatch()
    d.lines = json.dumps([{"amount_minor": 100}])
    d.total_minor = total
    d.status = status
    d.get_doc_before_save = lambda: (
        types.SimpleNamespace(status=before) if before else None)
    return d


def _instant(status, before=None):
    d = LiveryInstantPayout()
    d.status = status
    d.get_doc_before_save = lambda: (
        types.SimpleNamespace(status=before) if before else None)
    return d


@pytest.mark.parametrize("before,after", [
    ("DRAFT", "APPROVED"), ("APPROVED", "PAID"), ("DRAFT", "CANCELLED"),
    ("PAID", "PAID"), (None, "DRAFT")])
def test_batch_forward_allowed(before, after):
    _batch(after, before).validate()


@pytest.mark.parametrize("before,after", [
    ("PAID", "DRAFT"), ("PAID", "APPROVED"), ("APPROVED", "DRAFT"),
    ("CANCELLED", "DRAFT"), ("DRAFT", "PAID")])
def test_batch_backward_or_skipped_refused(before, after):
    with pytest.raises(Exception):
        _batch(after, before).validate()


def test_batch_refusal_is_plain_words():
    msg = status_change_problem("PAID", "DRAFT", LEGAL_TRANSITIONS)
    assert "Paid" in msg and "_" not in msg and "→" not in msg


def test_batch_total_mismatch_refused():
    with pytest.raises(Exception, match="total"):
        _batch("DRAFT", total=99).validate()


def test_unknown_status_refused():
    with pytest.raises(Exception):
        _batch("WHATEVER").validate()


@pytest.mark.parametrize("before,after", [
    ("REQUESTED", "PROCESSING"), ("REQUESTED", "PAID"),
    ("REQUESTED", "FAILED"), ("PROCESSING", "PAID"), (None, "REQUESTED")])
def test_instant_forward_allowed(before, after):
    _instant(after, before).validate()


@pytest.mark.parametrize("before,after", [
    ("PAID", "REQUESTED"), ("FAILED", "PROCESSING"),
    ("PROCESSING", "REQUESTED"), ("REJECTED", "PAID")])
def test_instant_backward_refused(before, after):
    with pytest.raises(Exception):
        _instant(after, before).validate()


def test_instant_terminal_message():
    msg = status_change_problem("PAID", "REQUESTED",
                                LEGAL_INSTANT_TRANSITIONS, multi_step=True)
    assert "can no longer change" in msg
