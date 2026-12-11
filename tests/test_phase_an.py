"""Phase AN — GA parity gaps: promos, driver extras, lost & found."""

import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "livery_core"))

from livery_core.rate_engine.engine import (  # noqa: E402
    QuoteContext, price)
from livery_core.rate_engine.promos import (  # noqa: E402
    InMemoryPromoStore, PromoCode, PromoError, PromoKind, apply_promo,
    validate_promo)
from livery_core.dispatch.extras import (  # noqa: E402
    ExtrasError, cash_extra, extras_total, to_invoice_lines,
    validate_extras, waiting_extra)
from livery_core.dispatch.lost_found import (  # noqa: E402
    LostFoundCase, LostFoundError, assert_transition, match_score,
    suggest_matches)

NOW = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)


def ctx(currency="EUR", base=10000):
    return QuoteContext(tenant="lisboa_prime", currency=currency,
                        service_class="sedan", base_minor=base,
                        pickup_at=NOW, pickup_lat=0, pickup_lng=0,
                        lead_minutes=60)


# --- AN-1 promos ------------------------------------------------------------

def test_percent_promo_discounts_and_traces():
    store = InMemoryPromoStore()
    store.put(PromoCode(code="WELCOME10", tenant="lisboa_prime",
                        kind=PromoKind.PERCENT, value=10))
    q = price(ctx(), rules=[])
    promo = validate_promo(store, tenant="lisboa_prime", code="WELCOME10",
                           customer="c1", currency="EUR", now=NOW)
    apply_promo(q, promo)
    assert q.final_minor == 9000
    assert q.applied[-1].rule == "promo:WELCOME10"
    assert q.applied[-1].delta_minor == -1000
    store.record_use("lisboa_prime", "WELCOME10", "c1", "q_1")
    try:  # per-customer cap (default 1)
        validate_promo(store, tenant="lisboa_prime", code="WELCOME10",
                       customer="c1", currency="EUR", now=NOW)
        assert False
    except PromoError as e:
        assert "already used" in str(e)


def test_flat_promo_currency_fence_and_floor():
    store = InMemoryPromoStore()
    store.put(PromoCode(code="NGN500", tenant="lagos_vip",
                        kind=PromoKind.FLAT_MINOR, value=50000,
                        currency="NGN"))
    promo = validate_promo(store, tenant="lagos_vip", code="NGN500",
                           customer="c1", currency="NGN", now=NOW)
    q = price(ctx(currency="NGN", base=30000), rules=[])
    apply_promo(q, promo)
    assert q.final_minor == 0          # floored at zero, never negative
    eur_q = price(ctx(currency="EUR"), rules=[])
    try:
        validate_promo(store, tenant="lagos_vip", code="NGN500",
                       customer="c1", currency="EUR", now=NOW)
        assert False
    except PromoError as e:
        assert "never blend" in str(e)
    _ = eur_q


def test_promo_expiry_and_global_cap():
    store = InMemoryPromoStore()
    store.put(PromoCode(code="OLD", tenant="t", kind=PromoKind.PERCENT,
                        value=5, valid_until=NOW - timedelta(days=1)))
    try:
        validate_promo(store, tenant="t", code="OLD", customer="c",
                       currency="EUR", now=NOW)
        assert False
    except PromoError as e:
        assert "expired" in str(e)
    store.put(PromoCode(code="ONEUSE", tenant="t", kind=PromoKind.PERCENT,
                        value=5, max_uses=1, per_customer_limit=99))
    store.record_use("t", "ONEUSE", "c9", "q_9")
    try:
        validate_promo(store, tenant="t", code="ONEUSE", customer="c1",
                       currency="EUR", now=NOW)
        assert False
    except PromoError as e:
        assert "fully redeemed" in str(e)


# --- AN-2 extras ------------------------------------------------------------

def test_waiting_is_computed_never_typed():
    w = waiting_extra(minutes=25, rate_per_minute_minor=100, currency="EUR")
    assert w.amount_minor == 2500 and w.waiting_minutes == 25
    try:
        cash_extra(kind="waiting", amount_minor=9999, currency="EUR")
        assert False
    except ExtrasError as e:
        assert "computed" in str(e)


def test_cash_extra_receipt_gate_and_currency_fence():
    big = cash_extra(kind="tolls", amount_minor=6000, currency="EUR",
                     receipt_ref="rcpt_1")
    assert big.receipt_ref == "rcpt_1"
    try:
        cash_extra(kind="parking", amount_minor=6000, currency="EUR")
        assert False
    except ExtrasError as e:
        assert "receipt" in str(e)
    small = cash_extra(kind="tolls", amount_minor=450, currency="EUR")
    extras = validate_extras([small], booking_currency="EUR")
    assert extras_total(extras) == 450
    try:
        validate_extras([small], booking_currency="NGN")
        assert False
    except ExtrasError as e:
        assert "never blend" in str(e)


def test_extras_invoice_lines_and_duplicates():
    lines = to_invoice_lines(
        [cash_extra(kind="tolls", amount_minor=450, currency="EUR"),
         waiting_extra(minutes=10, rate_per_minute_minor=80,
                       currency="EUR")],
        item_codes={"tolls": "EXP-TOLL", "waiting": "EXP-WAIT"})
    assert lines[0]["item_code"] == "EXP-TOLL" and lines[0]["rate"] == 4.5
    assert "10 min" in lines[1]["description"]
    try:
        validate_extras(
            [cash_extra(kind="parking", amount_minor=100, currency="EUR"),
             cash_extra(kind="parking", amount_minor=100, currency="EUR")],
            booking_currency="EUR")
        assert False
    except ExtrasError as e:
        assert "duplicate" in str(e)
    # tolls repeat legitimately on multi-stop trips
    validate_extras(
        [cash_extra(kind="tolls", amount_minor=100, currency="EUR"),
         cash_extra(kind="tolls", amount_minor=200, currency="EUR")],
        booking_currency="EUR")
    try:
        to_invoice_lines([cash_extra(kind="tolls", amount_minor=100,
                                     currency="EUR")], item_codes={})
        assert False
    except ExtrasError as e:
        assert "no item code" in str(e)


# --- AN-3 lost & found -------------------------------------------------------

def case(cid, status, desc, ride="R1", reporter="passenger"):
    return LostFoundCase(case_id=cid, tenant="t1", ride=ride,
                         reporter=reporter, status=status,
                         description=desc, reported_at=NOW)


def test_lost_found_transition_law():
    assert_transition("LOST", "SEARCHING")
    assert_transition("SEARCHING", "MATCHED")
    assert_transition("MATCHED", "RETURNED")
    try:
        assert_transition("LOST", "RETURNED")   # skipping resolution
        assert False
    except LostFoundError:
        pass
    try:
        assert_transition("RETURNED", "HELD")   # terminal
        assert False
    except LostFoundError:
        pass
    try:
        case("c1", "MATCHED", "black wallet")
        assert False
    except LostFoundError as e:
        assert "born" in str(e)


def test_matching_suggests_never_resolves():
    lost = case("L1", "LOST", "black leather wallet with cards")
    found_same_ride = case("F1", "FOUND", "black wallet", reporter="driver")
    found_other_ride = case("F2", "FOUND", "black leather wallet",
                            ride="R9", reporter="driver")
    another_lost = case("L2", "LOST", "black leather wallet")
    s_same = match_score(lost, found_same_ride)
    s_other = match_score(lost, found_other_ride)
    assert s_same > s_other > 0
    assert match_score(lost, another_lost) == 0.0   # LOST×LOST never matches
    matches = suggest_matches(lost, [found_same_ride, found_other_ride,
                                     another_lost], threshold=0.5)
    assert matches and matches[0].case_id == "F1"
    assert all(m.status == "FOUND" for m in matches)


# --- AN-1 seam wiring: promo codes through the partner quote path ----------

def test_quote_path_applies_and_refuses_promos():
    from livery_core.bridge import (Estimation, InMemoryBookingStore,
                                    InMemoryQuoteStore, PartnerFlow)
    from livery_core.funds.idempotency import (IdempotencyGuard,
                                               InMemoryIdemStore)

    def flow(store):
        return PartnerFlow(
            estimator=lambda p, d: Estimation(base_minor=10000),
            guard=IdempotencyGuard(InMemoryIdemStore()),
            promo_store=store,
            quote_store=InMemoryQuoteStore(),
            booking_store=InMemoryBookingStore(),
            outbox_sink=lambda r: None)

    body = {"pickup": "A", "dropoff": "B",
            "pickup_at": "2026-12-12T09:30:00Z", "passengers": 2,
            "service_type": "transport", "currency": "EUR",
            "correlation_id": "sr-promo-1", "promo_code": "WELCOME10"}
    store = InMemoryPromoStore()
    store.put(PromoCode(code="WELCOME10", tenant="lisboa_prime",
                        kind=PromoKind.PERCENT, value=10))
    q = flow(store).request_quote(body, tenant="lisboa_prime",
                                  market="PT", rules=[], now=NOW)
    assert q["amount_minor"] == 9000
    # promo store not wired -> refused, never silently ignored
    try:
        flow(None).request_quote(body, tenant="lisboa_prime",
                                 market="PT", rules=[], now=NOW)
        assert False
    except Exception as e:
        assert "not enabled" in str(e)
    # unknown code -> refused
    body2 = {**body, "correlation_id": "sr-promo-2",
             "promo_code": "NOPE"}
    try:
        flow(store).request_quote(body2, tenant="lisboa_prime",
                                  market="PT", rules=[], now=NOW)
        assert False
    except Exception as e:
        assert "unknown promo" in str(e)
