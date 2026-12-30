"""Fleets that Concierge Engine sets up for its businesses.

When a business is approved on Concierge Engine, CE calls
POST /api/platform/fleets on this partner edge (cluster-internal, guarded
by a shared provisioning secret). That call:

  * adds the business's own fleet (tenant slug -> market) to the served
    tenants, durably, so a restart keeps it;
  * issues the fleet's own partner key, scoped to quotes + bookings only,
    and returns the plaintext ONCE (only its hash is stored);
  * revokes the previous key it issued for the same CE business, so a
    retry or "connect again" never leaves two live keys.

Fleets named in LIVERYOS_TENANTS (lisboa_prime, lagos_vip, ...) belong to
LiveryOS itself: a CE business can never claim or re-key them.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, Optional

from ..onboarding.apikeys import ApiKeyStore, issue_key

FLEET_SCOPES = frozenset({"quotes.request", "bookings.create"})
_FLEET_ID = re.compile(r"^[a-z0-9_]{3,48}$")
MARKETS = ("PT", "NG")


class FleetError(ValueError):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


@dataclass(frozen=True)
class Fleet:
    fleet_id: str
    name: str
    market: str
    ce_business_id: str
    created_at: datetime


class InMemoryFleetStore:
    def __init__(self):
        self._rows: Dict[str, Fleet] = {}

    def put_fleet(self, f: Fleet) -> None:
        self._rows[f.fleet_id] = f

    def get_fleet(self, fleet_id: str) -> Optional[Fleet]:
        return self._rows.get(fleet_id)

    def list_fleets(self) -> list:
        return list(self._rows.values())


class FleetRegistry:
    """Owns the live tenants map: every fleet added here is served at once."""

    def __init__(self, tenants: Dict[str, str], store, keys: ApiKeyStore):
        self.tenants = tenants            # the same dict the edge resolves
        self.static = frozenset(tenants)  # LiveryOS's own fleets
        self.store = store
        self.keys = keys
        self._lock = threading.Lock()
        for f in store.list_fleets():
            if f.fleet_id not in self.static:
                tenants[f.fleet_id] = f.market

    def provision(self, body: dict, now: Optional[datetime] = None) -> dict:
        now = now or datetime.now(timezone.utc)
        fleet_id = str(body.get("fleet_id") or "").strip()
        name = str(body.get("name") or "").strip()
        market = str(body.get("market") or "").strip().upper()
        biz = str(body.get("ce_business_id") or "").strip()
        if not _FLEET_ID.match(fleet_id):
            raise FleetError(400, "bad_fleet_id", "fleet_id must be 3-48 "
                             "lower-case letters, digits or _")
        if market not in MARKETS:
            raise FleetError(400, "bad_market", "market must be PT or NG")
        if not name or len(name) > 120:
            raise FleetError(400, "bad_name", "name is required (max 120)")
        if not biz or len(biz) > 64:
            raise FleetError(400, "bad_business", "ce_business_id required")
        label = "concierge:" + biz
        with self._lock:
            if fleet_id in self.static:
                raise FleetError(409, "fleet_taken",
                                 f"{fleet_id} is a LiveryOS fleet")
            have = self.store.get_fleet(fleet_id)
            if have is not None and have.ce_business_id != biz:
                raise FleetError(409, "fleet_taken",
                                 f"{fleet_id} belongs to another business")
            if have is not None and have.market != market:
                raise FleetError(409, "market_fixed",
                                 f"{fleet_id} already serves {have.market}")
            created = have is None
            fleet = have or Fleet(fleet_id=fleet_id, name=name,
                                  market=market, ce_business_id=biz,
                                  created_at=now)
            if created:
                self.store.put_fleet(fleet)
            self.tenants[fleet_id] = market
            for k in self.keys.for_tenant(fleet_id):
                if k.label == label and k.revoked_at is None:
                    self.keys.revoke(k.key_id, now)
            plaintext, rec = issue_key(self.keys, tenant=fleet_id,
                                       label=label, scopes=FLEET_SCOPES,
                                       now=now)
        return {"fleet_id": fleet_id, "market": market, "name": fleet.name,
                "created": created, "key_id": rec.key_id,
                "api_key": plaintext, "scopes": sorted(FLEET_SCOPES)}
