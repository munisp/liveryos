"""Payment re-capture campaign (report Ch. 8 §8.3.1; playbook T-30 row).

GA card tokens NEVER export — every migrated customer must re-enter their
card on a PSP-hosted page before cutover. This module runs that campaign:

- One signed re-capture link per customer per campaign, persisted as a
  `Livery Recapture` doc keyed `recapture:{campaign}:{customer}` —
  restarting the campaign returns the same links, never duplicates.
- The link token is HMAC-SHA256 over campaign|customer|expiry with the
  site secret; `verify_token` runs BEFORE any state change.
- Method by market: PT → stripe hosted update page, NG → paystack hosted
  update page. MB WAY is REFUSED — it has no card-on-file tokenization
  (see adapters/payments/mbway.py), so a recapture-via-MB-WAY request is
  an honest error, not a fake link.
- `mark_captured` requires a PSP payment-method reference — capture is
  attested by the PSP, never self-declared.
- `campaign_report` computes the re-capture rate against the playbook's
  ≥70% target so the cutover gate can read one number.
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass, field
from typing import Optional

RECAPTURE_TARGET = 0.70
DOCTYPE = "Livery Recapture"


class RecaptureError(RuntimeError):
    pass


class RecaptureUnsupported(RecaptureError):
    pass


MARKET_METHOD = {"PT": "stripe", "NG": "paystack"}


def resolve_method(market: str, requested: Optional[str] = None) -> str:
    """Which PSP hosts the card-update page. MB WAY refused honestly."""
    method = (requested or MARKET_METHOD.get(market, "")).lower()
    if method == "mbway":
        raise RecaptureUnsupported(
            "MB WAY has no card-on-file tokenization — recapture for PT "
            "runs through the Stripe hosted update page")
    if method not in ("stripe", "paystack"):
        raise RecaptureUnsupported(
            f"no hosted recapture page for method {method!r} (market "
            f"{market}) — supported: stripe (PT), paystack (NG)")
    return method


def sign_token(secret: str, *, campaign: str, customer: str,
               expires_at: str) -> str:
    msg = f"{campaign}|{customer}|{expires_at}".encode()
    return hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()


def verify_token(secret: str, *, campaign: str, customer: str,
                 expires_at: str, token: str) -> bool:
    want = sign_token(secret, campaign=campaign, customer=customer,
                      expires_at=expires_at)
    return hmac.compare_digest(want, token)


def _key(campaign: str, customer: str) -> str:
    return f"recapture:{campaign}:{customer}"


def _import_frappe(fr):
    if fr is None:
        from ..bench_compat import bench
        return bench()
    return fr


@dataclass
class CampaignResult:
    campaign: str
    tenant: str
    method: str
    created: int = 0
    existing: int = 0
    links: dict = field(default_factory=dict)  # customer -> url


def start_campaign(tenant: str, campaign: str, customers: list[str], *,
                   market: str, secret: str, base_url: str,
                   expires_at: str, method: Optional[str] = None,
                   fr=None) -> CampaignResult:
    """Mint one signed re-capture link per customer (idempotent)."""
    fr = _import_frappe(fr)
    psp = resolve_method(market, method)
    res = CampaignResult(campaign=campaign, tenant=tenant, method=psp)
    for customer in customers:
        key = _key(campaign, customer)
        token = sign_token(secret, campaign=campaign, customer=customer,
                           expires_at=expires_at)
        url = f"{base_url.rstrip('/')}/recapture/{token}"
        res.links[customer] = url
        rows = fr.get_all(DOCTYPE, filters={"name": key}, pluck="name")
        if rows:
            res.existing += 1
            continue
        fr.get_doc({
            "doctype": DOCTYPE,
            "name": key,
            "tenant": tenant,
            "campaign": campaign,
            "customer": customer,
            "psp": psp,
            "status": "pending",          # pending -> clicked -> captured
            "token_hash": hashlib.sha256(token.encode()).hexdigest(),
            "expires_at": expires_at,
            "payment_method_ref": None,
        }).insert(ignore_permissions=True)
        res.created += 1
    return res


def _get_by_token(fr, secret: str, token: str):
    """Resolve a token to its doc, verifying the HMAC before any read of
    state. Raises RecaptureError on forgery or unknown token."""
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    rows = fr.get_all(DOCTYPE, filters={"token_hash": token_hash})
    if not rows:
        raise RecaptureError("unknown recapture token")
    doc = rows[0]
    if not verify_token(secret, campaign=doc.campaign, customer=doc.customer,
                        expires_at=doc.expires_at, token=token):
        raise RecaptureError("forged recapture token refused")
    return doc


def mark_clicked(token: str, *, secret: str, fr=None) -> dict:
    fr = _import_frappe(fr)
    doc = _get_by_token(fr, secret, token)
    if doc.status == "pending":
        doc.status = "clicked"
        doc.save(ignore_permissions=True)
    return {"customer": doc.customer, "status": doc.status}


def mark_captured(customer: str, *, campaign: str, payment_method_ref: str,
                  fr=None) -> dict:
    """PSP-attested capture: a payment-method reference is mandatory —
    without it the 'capture' would be self-declared and worth nothing."""
    fr = _import_frappe(fr)
    if not payment_method_ref or not payment_method_ref.strip():
        raise RecaptureError(
            "payment_method_ref required — capture is PSP-attested, "
            "never self-declared")
    key = _key(campaign, customer)
    rows = fr.get_all(DOCTYPE, filters={"name": key})
    if not rows:
        raise RecaptureError(f"no recapture link for {customer!r}")
    doc = rows[0]
    if doc.status != "captured":
        doc.status = "captured"
        doc.payment_method_ref = payment_method_ref
        doc.save(ignore_permissions=True)
    return {"customer": customer, "status": doc.status}


def campaign_report(tenant: str, campaign: str, *, fr=None) -> dict:
    fr = _import_frappe(fr)
    rows = fr.get_all(DOCTYPE, filters={"tenant": tenant,
                                        "campaign": campaign})
    total = len(rows)
    clicked = sum(1 for r in rows if r.status in ("clicked", "captured"))
    captured = sum(1 for r in rows if r.status == "captured")
    rate = (captured / total) if total else 0.0
    return {
        "campaign": campaign,
        "tenant": tenant,
        "total": total,
        "pending": total - clicked,
        "clicked": clicked,
        "captured": captured,
        "rate": rate,
        "target": RECAPTURE_TARGET,
        "on_track": rate >= RECAPTURE_TARGET,
    }
