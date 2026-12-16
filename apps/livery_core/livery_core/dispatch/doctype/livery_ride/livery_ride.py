"""Livery Ride — operational ride record (report Ch. 2 §2.2.1).

Parallel workflow state beside the ERPNext sales pipeline: the Sales Order
carries the commercial lifecycle; this DocType carries the dispatch lifecycle.
Status transitions are validated here (legal graph), never by client code.

rate_trace stores the rate engine's full evaluation trace (applied rules,
deltas, override audit) so every quote is explainable after the fact —
the property GA's rate module has and the parity replay (Gate 3) depends on.

Phase AM: the Document class is now real. `validate()` enforces the legal
transition graph against the DATABASE value (not the client's claim), so
no API path — bench UI, REST, or partner sync — can skip a state. The
class stays importable without frappe so the graph remains pytest-able.
"""

from __future__ import annotations

LEGAL_TRANSITIONS = {
    "QUOTED": {"ASSIGNED", "CANCELLED"},
    # ASSIGNED→QUOTED is the board requeue (driver fell through, ride goes
    # back to the board). Phase 2 dispatch board depends on it.
    "ASSIGNED": {"EN_ROUTE", "CANCELLED", "NO_SHOW", "QUOTED"},
    "EN_ROUTE": {"AT_PICKUP", "CANCELLED"},
    "AT_PICKUP": {"IN_PROGRESS", "NO_SHOW"},
    "IN_PROGRESS": {"COMPLETED"},
    "COMPLETED": {"INVOICED"},
    "INVOICED": set(),
    "CANCELLED": set(),
    "NO_SHOW": set(),
}


def can_transition(current: str, target: str) -> bool:
    return target in LEGAL_TRANSITIONS.get(current, set())


def transition_path(current: str, target: str) -> "list[str] | None":
    """BFS shortest legal path current→…→target (exclusive of current).
    None = unreachable. partner_sync uses this to walk a farmed-in ride
    to INVOICED without ever taking an illegal step."""
    if current == target:
        return []
    frontier, seen = [(current, [])], {current}
    while frontier:
        state, path = frontier.pop(0)
        for nxt in LEGAL_TRANSITIONS.get(state, ()):
            if nxt in seen:
                continue
            if nxt == target:
                return path + [nxt]
            seen.add(nxt)
            frontier.append((nxt, path + [nxt]))
    return None


class IllegalTransition(ValueError):
    pass


# Driver pay (2026-12-16): nothing ever filled driver_earning_minor, so every finished ride showed the
# chauffeur earning 0 and instant payouts had nothing to pay out. When a ride with a driver reaches
# COMPLETED, the driver earns this share of the final fare plus the whole tip, unless an operator has
# already entered an amount. Site config `livery_driver_share_pct` changes the share.
DEFAULT_DRIVER_SHARE_PCT = 70


def default_driver_earning(final_minor: int, tip_minor: int = 0,
                           share_pct: "float | int | None" = None) -> int:
    pct = DEFAULT_DRIVER_SHARE_PCT if share_pct is None else share_pct
    if not isinstance(pct, (int, float)) or isinstance(pct, bool) or not 0 <= pct <= 100:
        pct = DEFAULT_DRIVER_SHARE_PCT
    fare = max(0, int(final_minor or 0))
    return int(round(fare * pct / 100)) + max(0, int(tip_minor or 0))


def assert_transition(current: str, target: str) -> None:
    if current == target:
        return
    if not can_transition(current, target):
        nxt = sorted(LEGAL_TRANSITIONS.get(current, ()))
        raise IllegalTransition(
            f"ride cannot go {current} -> {target}. "
            + (f"From {current} it can only go to {' or '.join(nxt)}."
               if nxt else f"{current} is final: the status cannot change."))


try:
    from frappe.model.document import Document  # noqa: PLC0415 bench only
except ImportError:  # pytest without a bench
    class Document:  # type: ignore[no-redef]
        pass


class LiveryRide(Document):
    """Bench document class — transition graph is the law."""

    def validate(self):  # pragma: no cover — bench only
        import frappe  # noqa: PLC0415
        if self.is_new():
            if self.status != "QUOTED":
                frappe.throw(
                    "A ride is born QUOTED — dispatch status is driven "
                    "by the workflow, never by the create form")
            return
        previous = frappe.db.get_value("Livery Ride", self.name, "status")
        try:
            assert_transition(previous, self.status)
        except IllegalTransition as e:
            frappe.throw(str(e))
        if (self.status == "COMPLETED" and previous != "COMPLETED" and self.driver
                and not int(self.driver_earning_minor or 0)):
            self.driver_earning_minor = default_driver_earning(
                int(self.final_minor or self.quoted_minor or 0),
                int(getattr(self, "livery_tip_minor", 0) or 0),
                frappe.conf.get("livery_driver_share_pct"))
