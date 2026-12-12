"""Migration masters loader — GA driver roster → HRMS Driver masters
(playbook T-30 row: "Drivers/vehicles imported; compliance expiry dates
machine-readable").

- Find-or-create by deterministic name `GA-{tenant}-{license_no|phone}` —
  re-running the roster import updates nothing and duplicates nothing.
- Expiry dates are machine-readable from day one: ISO `YYYY-MM-DD` only.
  Anything else (GA's locale formats are inconsistent across tenants) is
  QUARANTINED with the raw value — never guessed, because a wrong expiry
  date is a compliance breach waiting for an airport run.
- `livery_compliance_valid` is computed at load with the same sweep the
  daily bench job uses, so the dispatch board's compliance filter is
  correct from the first migrated ride.
- Vehicles: LiveryOS has no Vehicle master doctype (rides carry a plate
  string); the GA vehicle plate + class are stored on the Driver master
  custom fields `livery_vehicle_plate` / `livery_vehicle_class`. When a
  Vehicle doctype lands, this is the single place to uplift.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Optional

from ..adapters.compliance import ComplianceRecord, evaluate


@dataclass
class MasterRowError:
    row_no: int
    raw: dict
    error: str


@dataclass
class MastersReport:
    tenant: str
    created: int = 0
    skipped_existing: int = 0
    quarantined: list[MasterRowError] = field(default_factory=list)
    drivers: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.quarantined


def _iso_date(raw: object, *, field_name: str) -> Optional[date]:
    """ISO date or None; anything else raises (quarantine, never guess)."""
    if raw is None or str(raw).strip() == "":
        return None
    s = str(raw).strip()
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        raise ValueError(
            f"{field_name} {s!r} is not ISO YYYY-MM-DD — normalize the "
            "export, do not let the loader guess a compliance date")


def import_drivers(rows: list[dict], *, tenant: str, market: str,
                   batch_id: str = "", today: Optional[date] = None,
                   fr=None) -> MastersReport:
    """Import a GA driver roster. Recognized columns (first match wins):
    name/full_name, phone, license_no/licence, license_expiry,
    medical_expiry, vehicle_plate/plate, vehicle_class/class."""
    if fr is None:
        import frappe  # type: ignore
        fr = frappe
    report = MastersReport(tenant=tenant)
    for i, row in enumerate(rows, start=2):  # row 1 = header
        try:
            driver_name = _load_driver(fr, row, tenant=tenant, market=market,
                                       batch_id=batch_id, today=today,
                                       report=report)
            if driver_name is not None:
                report.drivers.append(driver_name)
        except Exception as e:
            report.quarantined.append(
                MasterRowError(row_no=i, raw=dict(row), error=str(e)))
    return report


def _col(row: dict, *names: str) -> str:
    for n in names:
        v = row.get(n)
        if v is not None and str(v).strip() != "":
            return str(v).strip()
    return ""


def _load_driver(fr, row: dict, *, tenant: str, market: str, batch_id: str,
                 today: Optional[date], report: MastersReport) -> Optional[str]:
    full_name = _col(row, "name", "full_name", "driver")
    if not full_name:
        raise ValueError("driver row has no name")
    license_no = _col(row, "license_no", "licence", "license")
    phone = _col(row, "phone", "mobile")
    key = license_no or phone
    if not key:
        raise ValueError(f"driver {full_name!r} has neither license_no nor "
                         "phone — no deterministic key, refusing to guess")
    name = f"GA-{tenant}-{key}"
    if fr.get_all("Driver", filters={"name": name}, pluck="name"):
        report.skipped_existing += 1
        return None

    license_expiry = _iso_date(_col(row, "license_expiry", "licence_expiry"),
                               field_name="license_expiry")
    medical_expiry = _iso_date(_col(row, "medical_expiry", "medical"),
                               field_name="medical_expiry")

    # Compute compliance at load with the same evaluation the daily sweep
    # runs, so the dispatch board filter is correct from the first ride.
    rec = ComplianceRecord(driver_id=name, licence_expiry=license_expiry,
                           medical_expiry=medical_expiry, market=market)
    compliant = 1 if evaluate(rec, today or date.today()).compliant else 0

    doc = fr.get_doc({
        "doctype": "Driver",
        "name": name,
        "full_name": full_name,
        "cell_number": phone,
        "license_number": license_no,
        "license_expiry_date": license_expiry.isoformat() if license_expiry else None,
        "livery_medical_expiry": medical_expiry.isoformat() if medical_expiry else None,
        "livery_market": market,
        "livery_vehicle_plate": _col(row, "vehicle_plate", "plate"),
        "livery_vehicle_class": _col(row, "vehicle_class", "class"),
        "livery_compliance_valid": compliant,
        "livery_migration_batch": batch_id,
    })
    doc.insert(ignore_permissions=True)
    report.created += 1
    return name
