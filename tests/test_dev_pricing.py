"""partner-api dev pricing: each market priced in its own currency."""

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))


def load_server(monkeypatch, by_market):
    monkeypatch.setenv("LIVERYOS_DEV_BASE_MINOR", "4500000")
    monkeypatch.setenv("LIVERYOS_DEV_BASE_MINOR_BY_MARKET", by_market)
    spec = importlib.util.spec_from_file_location("serve_partner_api_t", ROOT / "scripts" / "serve_partner_api.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_price_follows_the_market(monkeypatch):
    srv = load_server(monkeypatch, "PT:9500, bad, NG:x")
    assert srv.DEV_BASE_BY_MARKET == {"PT": 9500}
    seen = {}

    class Probe(srv.DevPricedFlow):
        def __init__(self):
            pass

    def fake_super(self, body, *, market, **kw):
        seen[market] = srv.dev_base_minor()
    monkeypatch.setattr(srv.PartnerFlow, "request_quote", fake_super)
    Probe().request_quote({}, market="PT", tenant="lisboa_prime", rules=[])
    Probe().request_quote({}, market="NG", tenant="lagos_vip", rules=[])
    assert seen == {"PT": 9500, "NG": 4500000}
    assert srv.dev_base_minor() == 4500000   # outside a quote: the default


def test_price_adds_distance_when_points_sent(monkeypatch):
    monkeypatch.setenv("LIVERYOS_DEV_PER_KM_MINOR_BY_MARKET", "PT:400")
    srv = load_server(monkeypatch, "PT:6000")
    seen = []

    class Probe(srv.DevPricedFlow):
        def __init__(self):
            pass

    monkeypatch.setattr(srv.PartnerFlow, "request_quote",
                        lambda self, body, *, market, **kw: seen.append(srv.dev_base_minor()))
    from livery_core.bridge.partner_api import CE_SERVICE_TYPES
    body = {"pickup": "Lisbon airport", "dropoff": "Bairro Alto", "pickup_at": "2026-12-18T09:00:00Z",
            "passengers": 1, "service_type": sorted(CE_SERVICE_TYPES)[0], "currency": "EUR",
            "correlation_id": "c1", "pickup_lat": 38.7742, "pickup_lng": -9.1342,
            "dropoff_lat": 38.7223, "dropoff_lng": -9.1393}
    Probe().request_quote(body, market="PT", tenant="lisboa_prime", rules=[])
    Probe().request_quote({k: v for k, v in body.items() if "_l" not in k}, market="PT",
                          tenant="lisboa_prime", rules=[])
    assert seen == [9000, 6000]     # EUR 60 + ~7.5 road km x EUR 4, rounded to whole euros; no points: base
