"""Breadcrumb order for LiveryOS pages (setup/navigation.py)."""
import importlib, sys, types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "livery_core"))


def _nav():
    sys.modules.setdefault("frappe", types.ModuleType("frappe"))
    return importlib.import_module("livery_core.setup.navigation")


def test_liveryos_workspaces_come_first_for_its_modules():
    nav = _nav()
    out = nav.liveryos_first({"Selling": ["Selling", "CRM"], "Dispatch": ["Admin", "LiveryOS"], "Stock": ["Stock"]},
                             ["Selling", "Dispatch", "Accounts"], ["LiveryOS", "Money", "Admin"])
    assert out["Selling"] == ["LiveryOS", "Money", "Admin", "Selling", "CRM"]
    assert out["Dispatch"] == ["LiveryOS", "Money", "Admin"]
    assert out["Accounts"] == ["LiveryOS", "Money", "Admin"]
    assert out["Stock"] == ["Stock"]  # modules without a LiveryOS page keep their own


def test_input_is_not_changed():
    nav = _nav()
    src = {"Selling": ["Selling"]}
    nav.liveryos_first(src, ["Selling"], ["LiveryOS"])
    assert src == {"Selling": ["Selling"]}
