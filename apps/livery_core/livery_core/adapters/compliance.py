"""Chauffeur compliance — daily expiry sweep (gap-list item 12; hooks.py
daily target). The pure decision logic is framework-free; the bench wrapper
is thin.

A chauffeur whose licence or medical lapses must drop out of dispatch
eligibility (dispatch.board.DriverState.compliance_valid reads this) and
trigger an alert well before the date — not after the first failed roadside
check. Portugal: TVDE driver certification + criminal-record currency;
Nigeria: LASG/LASTMA e-hailing permits for Lagos operators + medical.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Optional


@dataclass(frozen=True)
class ComplianceRecord:
    driver_id: str
    licence_expiry: Optional[date]        # None = no date on file → non-compliant
    medical_expiry: Optional[date]
    market: str = "PT"                    # PT | NG — drives which docs are mandatory


@dataclass(frozen=True)
class ComplianceStatus:
    driver_id: str
    compliant: bool
    expiring_within_days: Optional[int]   # min days to nearest expiry, if compliant
    problems: tuple[str, ...]


def evaluate(rec: ComplianceRecord, today: date, warn_days: int = 30) -> ComplianceStatus:
    """Both documents mandatory, both must be in date. Missing date = not
    compliant (you cannot prove validity you don't have)."""
    problems: list[str] = []
    nearest: Optional[int] = None
    for label, expiry in (("licence", rec.licence_expiry), ("medical", rec.medical_expiry)):
        if expiry is None:
            problems.append(f"{label} expiry not on file")
            continue
        days = (expiry - today).days
        if days < 0:
            problems.append(f"{label} expired {-days} days ago")
        else:
            nearest = days if nearest is None else min(nearest, days)
            if days <= warn_days:
                problems.append(f"{label} expires in {days} days")
    compliant = not any("not on file" in p or "expired" in p for p in problems)
    return ComplianceStatus(
        rec.driver_id, compliant,
        nearest if compliant else None,
        tuple(problems),
    )


def sweep(records: list[ComplianceRecord], today: date,
          warn_days: int = 30) -> dict:
    """Whole-fleet daily sweep → counts + the actionable lists the console
    renders (expired = pull from dispatch NOW; expiring = chase paperwork)."""
    expired, expiring, ok = [], [], []
    for rec in records:
        st = evaluate(rec, today, warn_days)
        if not st.compliant:
            expired.append(st)
        elif st.problems:
            expiring.append(st)
        else:
            ok.append(st)
    return {"total": len(records), "ok": len(ok), "ok_list": ok,
            "expiring": expiring, "non_compliant": expired}


def verified_expiries(documents) -> dict:
    """{driver_id: {"licence": date, "medical": date}} from VERIFIED driver
    documents only (latest expiry per kind). Pending or rejected uploads
    never count."""
    out: dict = {}
    for d in documents:
        if (d.get("verification") or "") != "VERIFIED":
            continue
        kind, exp, drv = d.get("kind"), d.get("expiry_date"), d.get("driver_id")
        if kind not in ("licence", "medical") or not exp or not drv:
            continue
        cur = out.setdefault(drv, {}).get(kind)
        if cur is None or exp > cur:
            out[drv][kind] = exp
    return out


def build_records(drivers, documents=()) -> list:
    """One ComplianceRecord per Driver. A VERIFIED document's expiry wins
    over the date typed on the Driver (it is the evidence)."""
    docs = verified_expiries(documents)
    records = []
    for d in drivers:
        v = docs.get(d["name"], {})
        records.append(ComplianceRecord(
            driver_id=d["name"],
            licence_expiry=v.get("licence") or d.get("expiry_date"),
            medical_expiry=v.get("medical") or d.get("livery_medical_expiry"),
            market=d.get("livery_market") or "PT",
        ))
    return records


def validity_flags(result: dict) -> dict:
    """{driver_id: 1|0} for EVERY chauffeur in a sweep result: 1 when all
    dates are in date (expiring soon still counts as valid), else 0."""
    flags = {st.driver_id: 0 for st in result["non_compliant"]}
    for st in result["expiring"] + result.get("ok_list", []):
        flags[st.driver_id] = 1
    return flags


def alert_recipients(fleet_managers) -> list:
    """Compliance alerts go to the Fleet Managers; Administrator only when
    there are none."""
    users = sorted({u for u in fleet_managers
                    if u and u not in ("Guest", "Administrator")})
    return users or ["Administrator"]


def check_chauffeur_expiry():  # pragma: no cover — bench only
    """hooks.py daily target. Reads each Driver's licence/medical expiry
    (a VERIFIED Livery Driver Document's expiry wins over the Driver's own
    date), runs the sweep, alerts the Fleet Managers about actionables, and
    stamps livery_compliance_valid on EVERY Driver for the board."""
    import frappe  # noqa: PLC0415
    from datetime import date as _date

    today = _date.today()
    drivers = frappe.get_all(
        "Driver",
        fields=["name", "expiry_date", "livery_medical_expiry",
                "livery_market", "livery_compliance_valid"],
    )
    documents = frappe.get_all(
        "Livery Driver Document",
        filters={"verification": "VERIFIED"},
        fields=["driver_id", "kind", "expiry_date", "verification"],
    ) if frappe.db.exists("DocType", "Livery Driver Document") else []
    result = sweep(build_records(drivers, documents), today)
    current = {d["name"]: int(d.get("livery_compliance_valid") or 0)
               for d in drivers}
    for driver_id, flag in validity_flags(result).items():
        if current.get(driver_id) != flag:
            frappe.db.set_value("Driver", driver_id,
                                "livery_compliance_valid", flag,
                                update_modified=False)
    managers = frappe.get_all(
        "Has Role", filters={"role": "Fleet Manager", "parenttype": "User"},
        pluck="parent")
    enabled = set(frappe.get_all(
        "User", filters={"enabled": 1, "name": ["in", managers or [""]]},
        pluck="name"))
    recipients = alert_recipients(enabled)
    for st in result["non_compliant"] + result["expiring"]:
        for user in recipients:
            frappe.get_doc({
                "doctype": "Notification Log",
                "subject": f"Chauffeur compliance: {st.driver_id} — {'; '.join(st.problems)}",
                "for_user": user,
                "type": "Alert",
                "document_type": "Driver",
                "document_name": st.driver_id,
            }).insert(ignore_permissions=True)
    for st in result["non_compliant"]:
        frappe.logger("livery.compliance").warning(
            f"{st.driver_id} NON-COMPLIANT: {'; '.join(st.problems)}")
    # No commit here: the scheduler commits after the job (and a caller's
    # transaction stays its own to roll back).
    return {"total": result["total"], "ok": result["ok"],
            "expiring": len(result["expiring"]),
            "non_compliant": len(result["non_compliant"])}
