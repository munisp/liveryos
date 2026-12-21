"""BI layer validation — dashboards only reference real views, every query
is tenant-scoped, revenue is never blended across currencies."""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))

SQL_FILES = sorted((ROOT / "bi" / "sql").glob("*.sql"))
SQL = "\n".join(p.read_text() for p in SQL_FILES)
SQL_010 = (ROOT / "bi" / "sql" / "010_views.sql").read_text()
DASHBOARDS = sorted((ROOT / "bi" / "dashboards").glob("*.json"))


def _defined_views() -> set:
    return set(re.findall(r"CREATE OR REPLACE VIEW (\w+)", SQL))


def test_dashboards_exist_and_parse():
    assert len(DASHBOARDS) >= 2
    for path in DASHBOARDS:
        manifest = json.loads(path.read_text())
        assert manifest["name"].startswith("LiveryOS")
        assert manifest["cards"], f"{path.name} has no cards"


def test_every_card_references_a_real_view():
    views = _defined_views()
    assert views  # sanity
    for path in DASHBOARDS:
        for card in json.loads(path.read_text())["cards"]:
            assert card["view"] in views, (
                f"{path.name}:{card['title']} references {card['view']} "
                "which is not defined in 010_views.sql")
            assert card["view"] in card["query"]


def test_every_dashboard_query_is_tenant_scoped():
    for path in DASHBOARDS:
        for card in json.loads(path.read_text())["cards"]:
            assert "{{tenant}}" in card["query"], (
                f"{path.name}:{card['title']} is not tenant-scoped — "
                "cross-tenant leakage in BI is a breach")


def test_revenue_view_groups_by_currency_never_blends():
    m = re.search(r"CREATE OR REPLACE VIEW v_bi_revenue_per_day AS(.*?)ORDER BY",
                  SQL_010, re.S)
    assert m, "revenue view missing"
    body = m.group(1)
    assert "payload->>'currency'" in body
    assert "GROUP BY tenant, day, payload->>'currency'" in body


def test_no_float_money_in_views():
    # money may be divided for display (minor/100) in dashboard queries,
    # but the VIEWS themselves keep integer minor units.
    assert "paid_minor" in SQL_010
    assert "float" not in SQL.lower()
    assert "::numeric" not in SQL_010  # no silent numeric coercion in views


def test_contribution_views_keep_currencies_and_cost_kinds_apart():
    # FIN-04/FIN-05: contribution reporting groups BY currency (never
    # blended) and keeps direct vs allocated costs in separate columns.
    m = re.search(r"CREATE OR REPLACE VIEW v_bi_contribution_by_partner AS"
                  r"(.*?);", SQL, re.S)
    assert m, "contribution view missing (020_profitability_views.sql)"
    body = m.group(1)
    assert "currency" in body and "GROUP BY tenant, partner_ref, currency" in body
    assert "direct_costs_minor" in body and "allocated_minor" in body
    assert "policy_version" in SQL  # FIN-03: formula version on every row


def test_demand_attribution_view_exists():
    # BRD §6 commercial control: platform-generated vs existing business
    # must be reportable, auditable per row upstream.
    assert "v_bi_demand_attribution" in SQL
    assert "demand_origin" in SQL


def test_provisioner_requires_env_no_guessing():
    src = (ROOT / "scripts" / "provision-metabase.py").read_text()
    assert "refusing to guess credentials" in src
    assert "read-only" in src.lower()
