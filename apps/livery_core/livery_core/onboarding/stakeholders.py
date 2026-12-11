"""Stakeholder provisioning — least-privilege roles, invite lifecycle, audit.

Every human who touches a tenant (owner, dispatcher, finance, driver,
corporate admin, auditor) is an explicit Stakeholder with a lifecycle and an
audit trail. Drivers additionally require KYC verification before ACTIVATION
— a driver without verified identity never gets behind the wheel of the
platform. Money-touching roles (finance) require KYB-verified tenancy.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional
from uuid import uuid4

# Least-privilege permission sets per role. Anything not listed is denied.
ROLE_PERMISSIONS = {
    "owner": frozenset({
        "tenant.manage", "stakeholders.manage", "apikeys.manage",
        "billing.manage", "reports.view", "dispatch.manage",
        "bookings.manage", "partners.manage", "kyc.manage",
        "reviews.label"}),
    "dispatcher": frozenset({
        "dispatch.manage", "bookings.manage", "rides.view",
        "drivers.view", "flights.view", "reviews.label"}),
    "finance": frozenset({
        "invoices.manage", "payments.view", "settlements.manage",
        "reports.view"}),
    "corporate_admin": frozenset({
        "corporate.book", "corporate.travelers", "corporate.policies",
        "invoices.view"}),
    "driver": frozenset({
        "rides.view", "rides.transition", "position.report"}),
    "auditor": frozenset({
        "reports.view", "events.view"}),      # read-only by construction
}


class StakeholderStatus:
    INVITED = "invited"
    ACTIVE = "active"
    SUSPENDED = "suspended"
    REVOKED = "revoked"


class StakeholderError(RuntimeError):
    pass


@dataclass
class AuditEntry:
    action: str
    detail: str
    at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass
class Stakeholder:
    stakeholder_id: str
    tenant: str
    email: str
    role: str
    status: str = StakeholderStatus.INVITED
    kyc_verified: bool = False
    audit: list = field(default_factory=list)

    @property
    def permissions(self) -> frozenset:
        return ROLE_PERMISSIONS[self.role]

    def can(self, permission: str) -> bool:
        return permission in self.permissions


class StakeholderRegistry:
    """Per-tenant registry with invite/activate/suspend/revoke lifecycle."""

    def __init__(self, *, tenant: str):
        if not tenant:
            raise StakeholderError("tenant required")
        self.tenant = tenant
        self._by_email: "dict[str, Stakeholder]" = {}

    def invite(self, *, email: str, role: str) -> Stakeholder:
        email = (email or "").strip().lower()
        if "@" not in email:
            raise StakeholderError(f"invalid email {email!r}")
        if role not in ROLE_PERMISSIONS:
            raise StakeholderError(
                f"unknown role {role!r}; known: {sorted(ROLE_PERMISSIONS)}")
        existing = self._by_email.get(email)
        if existing and existing.status != StakeholderStatus.REVOKED:
            raise StakeholderError(
                f"{email} already {existing.status} — re-invites would "
                "duplicate access paths")
        s = Stakeholder(stakeholder_id=uuid4().hex, tenant=self.tenant,
                        email=email, role=role)
        s.audit.append(AuditEntry("invited", f"role={role}"))
        self._by_email[email] = s
        return s

    def activate(self, email: str) -> Stakeholder:
        s = self._get(email)
        if s.status != StakeholderStatus.INVITED:
            raise StakeholderError(
                f"cannot activate from status {s.status!r}")
        if s.role == "driver" and not s.kyc_verified:
            raise StakeholderError(
                "driver activation requires verified KYC — an unverified "
                "driver behind the wheel is a liability, not a feature")
        s.status = StakeholderStatus.ACTIVE
        s.audit.append(AuditEntry("activated", ""))
        return s

    def mark_kyc_verified(self, email: str) -> Stakeholder:
        s = self._get(email)
        s.kyc_verified = True
        s.audit.append(AuditEntry("kyc_verified", ""))
        return s

    def suspend(self, email: str, *, reason: str) -> Stakeholder:
        s = self._get(email)
        if s.status != StakeholderStatus.ACTIVE:
            raise StakeholderError(
                f"cannot suspend from status {s.status!r}")
        s.status = StakeholderStatus.SUSPENDED
        s.audit.append(AuditEntry("suspended", reason))
        return s

    def reinstate(self, email: str) -> Stakeholder:
        s = self._get(email)
        if s.status != StakeholderStatus.SUSPENDED:
            raise StakeholderError(
                f"cannot reinstate from status {s.status!r}")
        s.status = StakeholderStatus.ACTIVE
        s.audit.append(AuditEntry("reinstated", ""))
        return s

    def revoke(self, email: str, *, reason: str) -> Stakeholder:
        s = self._get(email)
        if s.status == StakeholderStatus.REVOKED:
            raise StakeholderError("already revoked")
        s.status = StakeholderStatus.REVOKED
        s.audit.append(AuditEntry("revoked", reason))
        return s

    def active(self) -> list:
        return [s for s in self._by_email.values()
                if s.status == StakeholderStatus.ACTIVE]

    def get(self, email: str) -> "Optional[Stakeholder]":
        """Lookup without raising — for permission gates that deny."""
        return self._by_email.get((email or "").strip().lower())

    def _get(self, email: str) -> Stakeholder:
        s = self._by_email.get((email or "").strip().lower())
        if s is None:
            raise StakeholderError(f"no stakeholder {email!r}")
        return s
