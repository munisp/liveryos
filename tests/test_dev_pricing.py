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
