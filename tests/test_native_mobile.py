"""Native mobile structural validation — no Flutter SDK in CI, so we check
the contract surface: pubspec sanity, honesty markers in the Dart source,
and parity with the PWA rules (ETA labels, offline labels, masked calls)."""
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DRIVER = ROOT / "apps" / "driver_flutter"
PASSENGER = ROOT / "apps" / "passenger_flutter"


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def test_pubspecs_parse_and_pin_dependencies():
    for app in (DRIVER, PASSENGER):
        spec = yaml.safe_load(_read(app / "pubspec.yaml"))
        assert spec["publish_to"] == "none"
        assert "flutter" in spec["dependencies"]
        # every dependency is version-pinned — no `any` in a shipping app
        for dep, ver in spec["dependencies"].items():
            if isinstance(ver, str):
                assert ver != "any", f"{app.name}:{dep} unpinned"


def test_driver_app_reports_positions_with_device_timestamps():
    src = _read(DRIVER / "lib" / "position_reporter.dart")
    assert "pos.timestamp.toUtc().toIso8601String()" in src
    assert "never adjusts" in src or "never fake" in src or "no fake fixes" in src


def test_driver_transitions_are_journaled_offline_not_applied_locally():
    src = _read(DRIVER / "lib" / "ride_queue.dart")
    assert "_journal" in src and "_flushJournal" in src
    assert "server confirms on flush" in src  # no optimistic local state


def test_masked_calling_never_falls_back_to_raw_numbers():
    driver_src = _read(DRIVER / "lib" / "ride_queue.dart")
    pax_src = _read(PASSENGER / "lib" / "tracking_screen.dart")
    assert "Calling unavailable" in driver_src
    assert "Calling unavailable" in pax_src
    assert "masked_proxy" in pax_src


def test_passenger_eta_keeps_source_label():
    src = _read(PASSENGER / "lib" / "tracking_screen.dart")
    assert "eta_source" in src
    assert re.search(r"'~\$minutes min \(", src), "ETA lost its source label"


def test_offline_states_are_labeled_with_timestamps():
    src = _read(PASSENGER / "lib" / "tracking_screen.dart")
    assert "last known state" in src
    driver_main = _read(DRIVER / "lib" / "main.dart")
    assert "queued offline" in driver_main


def test_whatsapp_channel_dependency_present_for_ng():
    spec = yaml.safe_load(_read(PASSENGER / "pubspec.yaml"))
    assert "url_launcher" in spec["dependencies"]  # WhatsApp-first share


# --- Phase AS: end-to-end build-out ----------------------------------------

def test_driver_extras_capture_mirrors_server_rules():
    src = _read(DRIVER / "lib" / "extras_capture.dart")
    # waiting computed, never typed
    assert "computedWaitingMinor" in src
    assert "never types" in src or "never enters" in src
    # receipt gate above threshold
    assert "kReceiptThresholdMinor = 5000" in src
    assert "Receipt required" in src
    # currency from the ride, never user input
    assert "rideCurrency" in src and "NEVER user input" in src
    # offline queue labeled, no fake capture
    assert "queued offline" in src
    assert "never shown" in src or "No fake success" in src
    # same bench endpoints as the PWA
    assert "livery_core.api.extras_api" in src


def test_driver_payouts_per_currency_and_paid_labeled():
    src = _read(DRIVER / "lib" / "payouts_screen.dart")
    assert "SEPARATE cards" in src and "never" in src
    assert "'paid'" in src and "not yet approved" in src
    # honest failure surface
    assert "pull to retry" in src
    assert "payout_api.my_batches" in src


def test_passenger_lost_found_human_confirmed_and_honest_failure():
    src = _read(PASSENGER / "lib" / "lost_found_screen.dart")
    assert "confirmed by our team" in src      # never auto-confirmed
    assert "nothing was filed" in src          # no fake success on error
    assert "lost_found_api" in src


def test_api_clients_send_tenant_and_correlation_headers():
    for app in (DRIVER, PASSENGER):
        src = _read(app / "lib" / "api_client.dart")
        assert "X-Tenant" in src
        assert "X-Correlation-Id" in src
        assert "NEVER swallows" in src or "never swallowed" in src


def test_android_scaffolds_present_with_honest_permissions():
    import xml.etree.ElementTree as ET
    ns = "{http://schemas.android.com/apk/res/android}"
    driver = ET.parse(DRIVER / "android" / "app" / "src" / "main"
                      / "AndroidManifest.xml")
    perms = {e.get(f"{ns}name") for e in driver.iter("uses-permission")}
    assert "android.permission.ACCESS_FINE_LOCATION" in perms
    assert "android.permission.FOREGROUND_SERVICE_LOCATION" in perms
    pax = ET.parse(PASSENGER / "android" / "app" / "src" / "main"
                   / "AndroidManifest.xml")
    pax_perms = {e.get(f"{ns}name") for e in pax.iter("uses-permission")}
    # passenger app must NOT request location — it tracks the car, not itself
    assert "android.permission.ACCESS_FINE_LOCATION" not in pax_perms
    for app in (DRIVER, PASSENGER):
        gradle = _read(app / "android" / "app" / "build.gradle")
        assert "minSdk = 24" in gradle            # NG device economics
        assert "never committed" in gradle        # no signing keys in repo
        plist = _read(app / "ios" / "Runner" / "Info.plist")
        assert "never shown" in plist             # masked-call honesty


def test_dart_unit_tests_ship_with_apps():
    assert (DRIVER / "test" / "extras_capture_test.dart").exists()
    assert (PASSENGER / "test" / "lost_found_test.dart").exists()
