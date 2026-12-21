"""Phase 101 — i18n catalogs (NFR-12) + SLA document presence (NFR-05/06)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))

from livery_core.i18n import (  # noqa: E402
    CATALOGS, SUPPORTED, I18nError, catalog, validate_catalogs)


class TestCatalogs:
    def test_structurally_valid(self):
        report = validate_catalogs()
        assert report["ok"], report["problems"]

    def test_both_required_languages_everywhere(self):
        for surface, langs in CATALOGS.items():
            for lang in SUPPORTED:
                assert lang in langs, f"{surface} missing {lang}"
                en = langs["en"]
                assert set(langs[lang]) == set(en)

    def test_no_empty_translations(self):
        for surface, langs in CATALOGS.items():
            for lang, cat in langs.items():
                for k, v in cat.items():
                    assert v.strip(), f"{surface}/{lang}/{k}"

    def test_fallback_is_explicit(self):
        cat, fb = catalog("passenger", "pt-PT")
        assert not fb and "reserva" in cat["booking_confirmed"]
        cat2, fb2 = catalog("passenger", "fr")
        assert fb2 and "confirmed" in cat2["booking_confirmed"]

    def test_unknown_surface_raises(self):
        import pytest
        with pytest.raises(I18nError):
            catalog("cockpit", "en")


class TestSlaDoc:
    def test_sla_document_covers_nfr_05_06(self):
        text = (ROOT / "docs" / "deployment" / "sla.md").read_text()
        for marker in ("99.5%", "maintenance", "P1", "p95",
                       "maintenance window", "RPO", "RTO",
                       "Honest boundary"):
            assert marker.lower() in text.lower(), marker
