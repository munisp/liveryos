import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent
                       / "apps" / "livery_core"))

from livery_core.funds.payouts import (  # noqa: E402
    EarningLine, PayoutError, build_batches, render_markdown)

P0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
P1 = datetime(2026, 12, 7, 23, 59, tzinfo=timezone.utc)
T = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)


def _e(ride, driver, amount, ccy="EUR", at=T, kind="earning"):
    return EarningLine(ride_id=ride, driver_id=driver, amount_minor=amount,
                       currency=ccy, earned_at=at, kind=kind)


def test_batches_grouped_per_driver_per_currency_never_blended():
    batches = build_batches("lisboa_prime", [
        _e("R-1", "drv-1", 4000),
        _e("R-2", "drv-1", 2500),
        _e("R-3", "drv-1", 90000, "NGN"),
        _e("R-4", "drv-2", 6000),
    ], P0, P1)
    assert len(batches) == 3
    by_key = {(b.driver_id, b.currency): b for b in batches}
    assert by_key[("drv-1", "EUR")].total_minor == 6500
    assert by_key[("drv-1", "NGN")].total_minor == 90000
    assert by_key[("drv-2", "EUR")].total_minor == 6000
    # penny-exact: total always equals sum of lines
    for b in batches:
        assert b.total_minor == sum(l.amount_minor for l in b.lines)


def test_batch_id_deterministic_and_content_sensitive():
    a = build_batches("lisboa_prime", [_e("R-1", "drv-1", 4000)], P0, P1)[0]
    b = build_batches("lisboa_prime", [_e("R-1", "drv-1", 4000)], P0, P1)[0]
    c = build_batches("lisboa_prime", [_e("R-1", "drv-1", 4001)], P0, P1)[0]
    assert a.batch_id == b.batch_id
    assert a.batch_id != c.batch_id
    assert a.batch_id.startswith("po_")


def test_out_of_window_and_empty_period_refused():
    with pytest.raises(PayoutError, match="outside"):
        build_batches("lisboa_prime",
                      [_e("R-1", "drv-1", 4000, at=P1 + timedelta(days=1))],
                      P0, P1)
    with pytest.raises(PayoutError):
        build_batches("lisboa_prime", [], P1, P0)


def test_negative_net_refused_never_autopaid():
    with pytest.raises(PayoutError, match="never auto-pay negative"):
        build_batches("lisboa_prime", [
            _e("R-1", "drv-1", 1000),
            _e("R-2", "drv-1", -5000, kind="reversal"),
        ], P0, P1)


def test_reversals_settle_within_batch():
    b = build_batches("lisboa_prime", [
        _e("R-1", "drv-1", 4000),
        _e("R-1", "drv-1", -1500, kind="reversal"),
    ], P0, P1)[0]
    assert b.total_minor == 2500
    md = render_markdown(b)
    assert "reversal" in md and "25.00 EUR" in md


def test_transition_graph_enforced():
    b = build_batches("lisboa_prime", [_e("R-1", "drv-1", 4000)], P0, P1)[0]
    assert b.status == "DRAFT"
    with pytest.raises(PayoutError, match="illegal"):
        b.transition("PAID")              # must approve first
    b2 = b.transition("APPROVED").transition("PAID")
    assert b2.status == "PAID"
    with pytest.raises(PayoutError, match="illegal"):
        b2.transition("CANCELLED")        # paid is immutable
