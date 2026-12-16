"""Phase 92 — operator-workflow gap closure (LimoAnywhere parity):
duty/time-clock/wake-up, screen pop, QuickBooks/ADP export,
airport greeter manifests, GNet self-certification harness."""
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))

from livery_core.operator_tools.duty import (  # noqa: E402
    DutyError, DutyStatus, TimeClock, WakeUpScheduler)
from livery_core.operator_tools.screen_pop import (  # noqa: E402
    CallerBooking, ScreenPopError, normalize_phone, render_pop, screen_pop)
from livery_core.operator_tools.accounting_export import (  # noqa: E402
    ExportError, ExportInvoice, InvoiceLine, PayoutEntry,
    to_adp_csv, to_quickbooks_csv)
from livery_core.operator_tools.airport_ops import (  # noqa: E402
    Arrival, Greeter, GreetStatus, ManifestError, assign_greeters,
    build_manifest, transition)
from livery_core.affiliates.gnet_certification import (  # noqa: E402
    DISCLAIMER, certify)

T0 = datetime(2027, 4, 1, 6, 0, tzinfo=timezone.utc)


# ------------------------------------------------------------- time clock
class TestTimeClock:
    def test_status_progression(self):
        tc = TimeClock()
        tc.record("d1", T0, DutyStatus.ON_DUTY)
        tc.record("d1", T0 + timedelta(hours=2), DutyStatus.ON_BREAK)
        tc.record("d1", T0 + timedelta(hours=3), DutyStatus.ON_DUTY)
        tc.record("d1", T0 + timedelta(hours=8), DutyStatus.OFF_DUTY)
        assert tc.status_at("d1", T0 - timedelta(minutes=1)) == DutyStatus.OFF_DUTY
        assert tc.status_at("d1", T0 + timedelta(hours=1)) == DutyStatus.ON_DUTY
        assert tc.status_at("d1", T0 + timedelta(hours=2, minutes=30)) == DutyStatus.ON_BREAK
        mins, caveats = tc.worked_minutes("d1", T0, T0 + timedelta(hours=8))
        assert mins == 7 * 60          # 2h + 5h on duty, 1h break excluded
        assert caveats == []

    def test_open_shift_caveat_not_guess(self):
        tc = TimeClock()
        tc.record("d1", T0, DutyStatus.ON_DUTY)
        mins, caveats = tc.worked_minutes("d1", T0, T0 + timedelta(hours=4))
        assert mins == 240
        assert caveats and "may differ" in caveats[0]

    def test_append_only_and_driver_required(self):
        tc = TimeClock()
        with pytest.raises(DutyError):
            tc.record("", T0, DutyStatus.ON_DUTY)
        tc.record("d1", T0, DutyStatus.ON_DUTY, note="correction: forgot clock-in")
        tc.record("d1", T0 + timedelta(minutes=1), DutyStatus.ON_DUTY)
        assert len(tc.entries_for("d1")) == 2   # correction appended, not edited


# ------------------------------------------------------------- wake-ups
class TestWakeUps:
    def _sched(self):
        calls, pages = [], []
        s = WakeUpScheduler(
            send_call=lambda d, r, m: calls.append((d, r, m)) or f"req-{len(calls)}",
            escalate=lambda d, r, why: pages.append((d, r, why)),
            lead_minutes=120, ack_timeout_minutes=10)
        return s, calls, pages

    def test_sends_due_and_records_request_id(self):
        s, calls, _ = self._sched()
        s.schedule(booking_ref="B1", driver_id="d1",
                   pickup_at=T0 + timedelta(hours=2))
        out = s.dispatch_due(T0)
        assert out["sent"] == ["B1"] and len(calls) == 1
        assert s.pending()[0].request_id == "req-1"

    def test_acknowledge_requires_sent(self):
        s, _, _ = self._sched()
        s.schedule(booking_ref="B1", driver_id="d1",
                   pickup_at=T0 + timedelta(hours=2))
        with pytest.raises(DutyError):
            s.acknowledge("B1", T0)            # never sent
        s.dispatch_due(T0)
        plan = s.acknowledge("B1", T0 + timedelta(minutes=2))
        assert plan.acknowledged()

    def test_unacked_escalates_inside_margin(self):
        s, calls, pages = self._sched()
        s.schedule(booking_ref="B1", driver_id="d1",
                   pickup_at=T0 + timedelta(hours=2), margin_minutes=30)
        s.dispatch_due(T0)                     # sent, never acked
        out = s.dispatch_due(T0 + timedelta(hours=1, minutes=31))
        assert out["escalated"] == ["B1"] and pages

    def test_missed_window_escalates_never_sends(self):
        s, calls, pages = self._sched()
        s.schedule(booking_ref="B1", driver_id="d1",
                   pickup_at=T0 + timedelta(hours=1))
        out = s.dispatch_due(T0 + timedelta(hours=2))  # pickup already passed
        assert calls == [] and out["escalated"] == ["B1"]

    def test_not_due_yet_is_noop(self):
        s, calls, _ = self._sched()
        s.schedule(booking_ref="B1", driver_id="d1",
                   pickup_at=T0 + timedelta(hours=3))
        assert s.dispatch_due(T0)["sent"] == [] and calls == []


# ------------------------------------------------------------- screen pop
def _bk(ref, phone, status, hours=2):
    return CallerBooking(ref=ref, passenger=f"Pax {ref}", phone=phone,
                         pickup_at=T0 + timedelta(hours=hours),
                         status=status, pickup_address="Lisbon Airport")


class TestScreenPop:
    def test_normalize(self):
        assert normalize_phone("+351 912 345 678") == "+351912345678"
        assert normalize_phone("00351 912-345-678") == "+351912345678"
        with pytest.raises(ScreenPopError):
            normalize_phone("")
        with pytest.raises(ScreenPopError):
            normalize_phone("call me maybe")

    def test_exact_active_match_soonest_first(self):
        bks = [_bk("B2", "+351912345678", "ASSIGNED", hours=5),
               _bk("B1", "351912345678", "EN_ROUTE", hours=2),
               _bk("B9", "+2348012345678", "ASSIGNED", hours=1)]
        res = screen_pop("+351 912345678", bks, now=T0)
        assert res.found and res.primary.ref == "B1"
        assert [b.ref for b in res.also] == ["B2"]

    def test_unknown_caller_honest_miss(self):
        res = screen_pop("+1555000111", [_bk("B1", "+351912345678", "ASSIGNED")], now=T0)
        assert not res.found and "no active booking" in res.reason

    def test_terminal_only_reports_terminal_refs(self):
        res = screen_pop("+351912345678",
                         [_bk("B7", "+351912345678", "COMPLETED")], now=T0)
        assert not res.found and res.terminal_refs == ("B7",)
        assert "terminal: B7" in render_pop(res)

    def test_render_pop_primary(self):
        res = screen_pop("+351912345678", [_bk("B1", "+351912345678", "ASSIGNED")], now=T0)
        line = render_pop(res)
        assert "B1" in line and "ASSIGNED" in line


# ------------------------------------------------------- accounting export
class TestAccountingExport:
    def _inv(self, ccy="EUR", n="INV-1"):
        return ExportInvoice(number=n, customer="Hotel Ritz",
                             invoice_date=T0.date(),
                             due_date=T0.date(), currency=ccy,
                             lines=(InvoiceLine("Airport transfer", 8500),
                                    InvoiceLine("Meet & greet", 1500)))

    def test_qbo_csv_minor_to_major(self):
        csv_text = to_quickbooks_csv([self._inv()])
        rows = csv_text.strip().split("\n")
        assert rows[0].startswith("InvoiceNo,Customer")
        assert "85.00" in rows[1] and "15.00" in rows[2]
        assert rows[1].endswith("EUR")

    def test_mixed_currency_refused(self):
        with pytest.raises(ExportError, match="never blended"):
            to_quickbooks_csv([self._inv("EUR"), self._inv("NGN", "INV-2")])

    def test_empty_and_zero_line_refused(self):
        with pytest.raises(ExportError):
            to_quickbooks_csv([])
        with pytest.raises(ExportError, match="no lines"):
            to_quickbooks_csv([
                ExportInvoice(number="INV-X", customer="C",
                              invoice_date=T0.date(), due_date=T0.date(),
                              currency="EUR", lines=())])

    def test_adp_csv(self):
        out = to_adp_csv([PayoutEntry("E1", "Chidi A", T0.date(),
                                      Decimal("38.5"), 1250000, "NGN")])
        assert "Regular Hours" in out and "38.5" in out and "12500.00" in out
        with pytest.raises(ExportError):
            to_adp_csv([PayoutEntry("E1", "A", T0.date(), Decimal("-1"), 1, "NGN")])
        with pytest.raises(ExportError, match="never blended"):
            to_adp_csv([PayoutEntry("E1", "A", T0.date(), Decimal(1), 1, "NGN"),
                        PayoutEntry("E2", "B", T0.date(), Decimal(1), 1, "EUR")])


# ------------------------------------------------------------ airport ops
def _arr(flight, minute, ref):
    return Arrival(flight=flight, eta=T0.replace(hour=10) + timedelta(minutes=minute),
                   passenger=f"Pax {ref}", booking_ref=ref)


class TestAirportOps:
    def test_capacity_and_window(self):
        g = [Greeter("Ana", capacity=1)]
        res = assign_greeters([_arr("TP101", 0, "B1"), _arr("BA209", 10, "B2")],
                              g, window_minutes=30)
        assert len(res["assignments"]) == 1 and len(res["unassigned"]) == 1
        # spread beyond the window → both covered
        res2 = assign_greeters([_arr("TP101", 0, "B1"), _arr("BA209", 60, "B2")],
                               g, window_minutes=30)
        assert len(res2["assignments"]) == 2

    def test_no_greeters_all_unassigned_loudly(self):
        res = assign_greeters([_arr("TP101", 0, "B1")], [])
        assert res["unassigned"] and res["assignments"] == []

    def test_manifest_shows_gap_in_header(self):
        m = build_manifest("LIS", T0, [_arr("TP101", 0, "B1"), _arr("BA209", 5, "B2")],
                           [Greeter("Ana", capacity=1)])
        text = m.render()
        assert "UNASSIGNED: 1" in text and "coverage gap" in text and "Ana" in text

    def test_transition_finality(self):
        m = build_manifest("LIS", T0, [_arr("TP101", 0, "B1")], [Greeter("Ana")])
        a = m.assignments[0]
        transition(a, GreetStatus.GREETED)
        with pytest.raises(ManifestError):
            transition(a, GreetStatus.NO_SHOW)
        with pytest.raises(ManifestError):
            transition(a, GreetStatus.ASSIGNED)


# ----------------------------------------------------- gnet certification
class TestGnetCertification:
    def test_battery_fully_passes(self):
        report = certify()
        assert report["failed"] == 0, \
            [s for s in report["scenarios"] if not s["passed"]]
        assert report["certified"] is True
        assert report["total"] >= 10

    def test_disclaimer_is_honest(self):
        report = certify()
        assert "NOT endorsed" in report["disclaimer"]
        assert "sandbox conformance pending" in report["disclaimer"]
        assert report["disclaimer"] == DISCLAIMER

    def test_every_scenario_named(self):
        for s in certify()["scenarios"]:
            assert s["name"] and s["detail"]
