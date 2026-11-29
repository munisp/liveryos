"""Threshold calibration — validate Jev confidence against tenant history.

Jev's probabilities are calibrated on aggregate; per-tenant thresholds still
have to be EARNED on real outcomes. This module replays recorded decisions
(intent prediction vs human truth, action taken vs outcome) and reports:
- calibration buckets (mean predicted confidence vs empirical accuracy) + ECE
- auto-quote precision under the current thresholds
- a suggested auto-quote threshold — only when there is enough data, and
  never below the floor that keeps automation honest.

Pure and deterministic: records in, report out. Suggestions are ADVISORY —
a human applies them to RoutingThresholds.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence

from .triage import RoutingThresholds

MIN_SAMPLES_FOR_SUGGESTION = 30    # below this, keep the defaults — honestly
TARGET_AUTO_QUOTE_SUCCESS = 0.95   # auto-quote must earn 95% empirical success
DEFAULT_SUGGESTION_FLOOR = 0.50    # never suggest automating on a coin flip


@dataclass(frozen=True)
class RecordedDecision:
    """One historical triage decision with its outcome.

    intent_true: human-verified intent label. intent_pred: what the decision
    layer said. confidence: top probability (None for fallback records).
    outcome_ok: did the routed action end well? None = unknown/pending."""
    intent_true: str
    intent_pred: str
    confidence: Optional[float]
    complexity: int
    action: str
    outcome_ok: Optional[bool]


@dataclass(frozen=True)
class CalibrationBucket:
    lo: float
    hi: float
    count: int
    mean_confidence: Optional[float]   # None when bucket empty
    empirical_accuracy: Optional[float]


@dataclass(frozen=True)
class CalibrationReport:
    n_records: int
    buckets: tuple                     # 10 CalibrationBucket over [0,1)
    expected_calibration_error: Optional[float]
    auto_quote_count: int
    auto_quote_success_rate: Optional[float]
    suggested_threshold: Optional[float]
    suggestion_reason: str


def _buckets(records: Sequence[RecordedDecision]) -> tuple:
    out = []
    for i in range(10):
        lo, hi = i / 10.0, (i + 1) / 10.0
        rs = [r for r in records
              if r.confidence is not None and lo <= r.confidence < (hi if i < 9 else hi + 1e-9)]
        if rs:
            mean_conf = sum(r.confidence for r in rs) / len(rs)
            acc = sum(1 for r in rs if r.intent_pred == r.intent_true) / len(rs)
            out.append(CalibrationBucket(lo, hi, len(rs),
                                         round(mean_conf, 4), round(acc, 4)))
        else:
            out.append(CalibrationBucket(lo, hi, 0, None, None))
    return tuple(out)


def _ece(buckets) -> Optional[float]:
    total = sum(b.count for b in buckets)
    if total == 0:
        return None
    err = sum(b.count * abs(b.mean_confidence - b.empirical_accuracy)
              for b in buckets if b.count)
    return round(err / total, 4)


def calibrate(records: Sequence[RecordedDecision],
              thresholds: Optional[RoutingThresholds] = None) -> CalibrationReport:
    """Replay recorded decisions and grade the current thresholds."""
    thresholds = thresholds or RoutingThresholds()
    if not records:
        raise ValueError("no records — calibration on zero data would be fiction.")
    records = tuple(records)
    buckets = _buckets(records)

    aq = [r for r in records if r.action == "auto_quote"]
    aq_scored = [r for r in aq if r.outcome_ok is not None]
    aq_rate = None
    if aq_scored:
        aq_rate = round(sum(1 for r in aq_scored if r.outcome_ok)
                        / len(aq_scored), 4)

    suggestion, reason = None, "insufficient data — keep current thresholds"
    labeled = [r for r in records if r.confidence is not None]
    if len(labeled) >= MIN_SAMPLES_FOR_SUGGESTION:
        # Highest confidence floor whose band still earns target success.
        correct = sorted((r for r in labeled if r.intent_pred == r.intent_true),
                         key=lambda r: r.confidence)
        wrong = [r for r in labeled if r.intent_pred != r.intent_true]
        # For candidate floors, success = share of correct at/above floor.
        candidates = sorted({round(r.confidence, 2) for r in labeled})
        best = None
        for cand in candidates:
            above = [r for r in labeled if r.confidence >= cand]
            if not above:
                continue
            success = sum(1 for r in above if r.intent_pred == r.intent_true) / len(above)
            if success >= TARGET_AUTO_QUOTE_SUCCESS:
                best = cand          # lowest qualifying floor → max automation
                break
        if best is None:
            reason = ("no threshold reaches "
                      f"{TARGET_AUTO_QUOTE_SUCCESS:.0%} success — keep humans "
                      "in the loop")
        else:
            suggestion = max(best, DEFAULT_SUGGESTION_FLOOR)
            cur = thresholds.auto_quote_min_confidence
            if suggestion > cur:
                reason = (f"raise auto_quote threshold {cur:.2f} -> "
                          f"{suggestion:.2f}: only bands at/above the "
                          f"suggested floor are observed meeting the "
                          f"{TARGET_AUTO_QUOTE_SUCCESS:.0%} target")
            elif suggestion < cur:
                reason = (f"lower auto_quote threshold {cur:.2f} -> "
                          f"{suggestion:.2f}: band above target — safe to "
                          "automate more")
            else:
                reason = f"current threshold {cur:.2f} already meets target"

    return CalibrationReport(
        n_records=len(records), buckets=buckets,
        expected_calibration_error=_ece(buckets),
        auto_quote_count=len(aq), auto_quote_success_rate=aq_rate,
        suggested_threshold=suggestion, suggestion_reason=reason)


def records_from_rows(rows) -> tuple:
    """Map dict rows (JSON/DB shaped) to RecordedDecision, validating hard.
    A malformed row is a loud error, not a skipped record — silently dropping
    data is how calibration reports become fiction."""
    out = []
    for i, r in enumerate(rows):
        try:
            conf = r.get("confidence")
            conf = float(conf) if conf is not None else None
            if conf is not None and (conf < 0.0 or conf > 1.0):
                raise ValueError("confidence out of range")
            comp = int(r["complexity"])
            outcome = r.get("outcome_ok")
            out.append(RecordedDecision(
                intent_true=str(r["intent_true"]),
                intent_pred=str(r["intent_pred"]),
                confidence=conf,
                complexity=comp,
                action=str(r["action"]),
                outcome_ok=(None if outcome is None else bool(outcome))))
        except (KeyError, TypeError, ValueError) as e:
            raise ValueError(f"row {i}: malformed record ({e}) — fix the "
                             "data, not the report.") from e
    return tuple(out)


def render_report(report: CalibrationReport, tenant: str) -> str:
    """Human-readable ops report. Prints honest Nones as '-'."""
    def fmt(v):
        return "-" if v is None else (f"{v:.4f}" if isinstance(v, float)
                                      else str(v))
    lines = [
        f"Jev calibration report — tenant {tenant}",
        f"records: {report.n_records}",
        f"expected calibration error: {fmt(report.expected_calibration_error)}",
        f"auto-quote: {report.auto_quote_count} decisions, "
        f"success {fmt(report.auto_quote_success_rate)}",
        "",
        "confidence buckets (band | n | mean conf | empirical accuracy):",
    ]
    for b in report.buckets:
        if b.count:
            lines.append(f"  [{b.lo:.1f},{b.hi:.1f}) | {b.count:>4} | "
                         f"{fmt(b.mean_confidence):>6} | {fmt(b.empirical_accuracy)}")
    lines += [
        "",
        f"suggested auto-quote threshold: "
        f"{'none' if report.suggested_threshold is None else format(report.suggested_threshold, '.2f')}",
        f"reason: {report.suggestion_reason}",
    ]
    return "\n".join(lines)
