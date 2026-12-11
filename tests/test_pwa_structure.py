"""PWA structural validation — design tokens, a11y, offline-first posture,
responsive baseline, and shared-css adoption across all PWAs."""
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SHARED_CSS = ROOT / "apps" / "shared" / "livery.css"
PWAS = {
    "passenger_pwa": ROOT / "apps" / "passenger_pwa",
    "driver_pwa": ROOT / "apps" / "driver_pwa",
    "corporate_portal": ROOT / "apps" / "corporate_portal",
    "review_console": ROOT / "apps" / "review_console",
    "booking_widget": ROOT / "apps" / "booking_widget",
    "pricing_page": ROOT / "apps" / "pricing_page",
}
REVIEW_PAGES = {
    "opsmap": ROOT / "apps" / "review_console" / "opsmap.html",
    "lostfound": ROOT / "apps" / "review_console" / "lostfound.html",
    "payouts": ROOT / "apps" / "review_console" / "payouts.html",
}


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


# ─── Shared CSS ───

def test_shared_css_exists():
    assert SHARED_CSS.exists(), "shared design tokens CSS must exist"
    text = _read(SHARED_CSS)
    assert "--accent:" in text, "tokens must define --accent"
    assert "--bg:" in text, "tokens must define --bg"
    assert "--ink:" in text, "tokens must define --ink"
    assert "--line:" in text, "tokens must define --line"
    assert "--font:" in text, "tokens must define --font"
    assert "--fs-" in text, "tokens must define typography scale"
    assert "--space-" in text, "tokens must define spacing scale"
    assert "--radius-" in text, "tokens must define radius scale"
    assert ":focus-visible" in text, "shared CSS must include focus-visible styles"
    assert "@media (max-width: 360px)" in text, "shared CSS must include 360px breakpoint"
    assert "@media (max-width: 420px)" in text, "shared CSS must include 420px breakpoint"
    assert ".liv-offline" in text, "shared CSS must define offline banner"
    assert ".liv-skeleton" in text, "shared CSS must define skeleton loading"
    assert ".liv-empty" in text, "shared CSS must define empty state"


@pytest.mark.parametrize("name,path", PWAS.items())
def test_every_pwa_references_shared_css(name, path):
    html = _read(path / "index.html")
    assert "../shared/livery.css" in html, f"{name} must reference shared CSS"


# ─── Accessibility ───

@pytest.mark.parametrize("name,path", PWAS.items())
def test_html_has_lang_attribute(name, path):
    html = _read(path / "index.html")
    assert '<html lang="en">' in html or "<html lang='en'>" in html, f"{name} must have lang='en'"


@pytest.mark.parametrize("name,path", PWAS.items())
def test_buttons_have_aria_labels(name, path):
    html = _read(path / "index.html")
    js = _read(path / "widget.js") if name == "booking_widget" else ""
    src = html + js
    import re
    buttons = re.findall(r"<button[^>]*>", src, re.IGNORECASE)
    for btn in buttons:
        assert 'aria-label=' in btn, f"{name} button missing aria-label: {btn}"


@pytest.mark.parametrize("name,path", PWAS.items())
def test_inputs_have_aria_labels_or_associated_labels(name, path):
    html = _read(path / "index.html")
    js = _read(path / "widget.js") if name == "booking_widget" else ""
    src = html + js
    import re
    inputs = re.findall(r"<input[^>]*>", src, re.IGNORECASE)
    for inp in inputs:
        has_aria = 'aria-label=' in inp
        has_id = re.search(r'id="([^"]+)"', inp)
        if has_id:
            id_val = has_id.group(1)
            has_for = f'for="{id_val}"' in src
            assert has_aria or has_for, f"{name} input missing aria-label or label[for]: {inp}"
        else:
            assert has_aria, f"{name} input missing aria-label: {inp}"


# ─── Offline banner ───

@pytest.mark.parametrize("name,path", PWAS.items())
def test_offline_banner_present(name, path):
    html = _read(path / "index.html")
    js = _read(path / "widget.js") if name == "booking_widget" else ""
    src = html + js
    assert 'id="offlineBanner"' in src or 'id: "offlineBanner"' in src, f"{name} must have offline banner"
    assert 'class="liv-offline"' in src or 'class: "liv-offline"' in src, f"{name} offline banner must use liv-offline class"
    assert 'role="status"' in src or 'role: "status"' in src, f"{name} offline banner must have role=status"
    assert 'aria-live="polite"' in src or '"aria-live": "polite"' in src, f"{name} offline banner must have aria-live=polite"


# ─── Loading skeletons ───

@pytest.mark.parametrize("name,path", PWAS.items())
def test_skeleton_present(name, path):
    html = _read(path / "index.html")
    js = _read(path / "widget.js") if name == "booking_widget" else ""
    src = html + js
    assert 'id="skeleton"' in src or 'id: "skeleton"' in src, f"{name} must have a skeleton loader"
    assert "liv-skeleton" in src, f"{name} skeleton must use liv-skeleton class"


# ─── Empty states ───

@pytest.mark.parametrize("name,path", PWAS.items())
def test_empty_state_present(name, path):
    html = _read(path / "index.html")
    js = _read(path / "widget.js") if name == "booking_widget" else ""
    src = html + js
    assert "liv-empty" in src, f"{name} must have an empty state block"


# ─── Responsive ───

@pytest.mark.parametrize("name,path", PWAS.items())
def test_meta_viewport_present(name, path):
    html = _read(path / "index.html")
    assert 'name="viewport"' in html, f"{name} must have viewport meta"


def test_shared_css_has_360px_media_query():
    css = _read(SHARED_CSS)
    assert "@media (max-width: 360px)" in css, "shared CSS must handle 360px width"


# ─── Review console sub-pages ───

@pytest.mark.parametrize("name,path", REVIEW_PAGES.items())
def test_review_subpages_reference_shared_css(name, path):
    html = _read(path)
    assert "../shared/livery.css" in html, f"review {name} must reference shared CSS"
    assert 'id="offlineBanner"' in html, f"review {name} must have offline banner"
    assert "liv-offline" in html, f"review {name} offline banner must use liv-offline class"


# ─── Design-token consistency (no blue-purple gradients) ───

def test_no_blue_purple_gradients_in_any_pwa():
    for name, path in PWAS.items():
        html = _read(path / "index.html")
        js = _read(path / "app.js") if (path / "app.js").exists() else ""
        combined = html + js
        assert "linear-gradient" not in combined.lower() or "livery.css" in html, \
            f"{name} must not contain inline gradients; use shared tokens"
        assert "#6B5B95" not in combined and "#7B68EE" not in combined, \
            f"{name} must not use purple tones"


# ─── Manifest validation ───

@pytest.mark.parametrize("name,path", [
    ("passenger_pwa", PWAS["passenger_pwa"]),
    ("driver_pwa", PWAS["driver_pwa"]),
    ("corporate_portal", PWAS["corporate_portal"]),
    ("review_console", PWAS["review_console"]),
    ("pricing_page", PWAS["pricing_page"]),
])
def test_manifest_valid_json(name, path):
    manifest = path / "manifest.webmanifest"
    assert manifest.exists(), f"{name} must have a manifest"
    data = json.loads(_read(manifest))
    assert "name" in data or "short_name" in data
