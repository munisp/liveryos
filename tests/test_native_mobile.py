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


# --- Phase AT: surface build-out --------------------------------------------

def test_driver_documents_screen_honest_verification():
    src = _read(DRIVER / "lib" / "documents_screen.dart")
    assert "Pending review — not yet verified" in src
    assert "does not make you compliant" in src   # upload ≠ compliance
    assert "nothing was stored" in src            # no fake success
    assert "document_api" in src


def test_driver_ride_cache_labeled_and_navigation_hands_off():
    src = _read(DRIVER / "lib" / "ride_cache.dart")
    assert "last known" in src
    assert "never re-implement navigation" in src
    assert "geo:" in src and "maps/dir" in src    # hand-off, not in-app nav


def test_passenger_history_receipts_rating_honest():
    src = _read(PASSENGER / "lib" / "history_screen.dart")
    assert "amount_label" in src                  # quoted vs final labeled
    assert "COMPLETED" in src                     # rate only completed
    assert "nothing was saved" in src             # no fake rating
    assert "passenger_api" in src


def test_passenger_booking_promo_and_multistop():
    src = _read(PASSENGER / "lib" / "booking_screen.dart")
    assert "promo_code" in src
    assert "refused, not ignored" in src          # promo honesty
    assert "'stops'" in src                       # multi-stop waypoints
    assert "never estimates a multi-stop price itself" in src


def test_review_console_payouts_and_matcher_and_opsmap():
    payouts = _read(ROOT / "apps" / "review_console" / "payouts.js")
    assert "pending_batches" in payouts and "transition_batch" in payouts
    assert "verbatim" in payouts
    matcher = _read(ROOT / "apps" / "review_console" / "lostfound.js")
    assert "confirm_match" in matcher and "HUMAN" in matcher
    opsmap = _read(ROOT / "apps" / "review_console" / "opsmap.js")
    assert "stale" in opsmap and "does not simulate pins" in opsmap
    assert "dispatch_map" in opsmap


def test_corporate_statements_roster_and_passenger_map():
    corp = _read(ROOT / "apps" / "corporate_portal" / "app.js")
    assert "corporate_api" in corp
    assert "remove_traveler" in corp and "invoices" in corp
    pax = _read(ROOT / "apps" / "passenger_pwa" / "app.js")
    assert "ride_track" in pax and "NEVER fabricates a path" in pax
    assert "loadTrack(ref)" in pax               # wired into render


# --- Phase AW: store-upload prep ---------------------------------------------

def test_keystore_properties_template_exists_for_both_apps():
    for app in (DRIVER, PASSENGER):
        template = app / "android" / "keystore.properties.template"
        assert template.exists(), f"{app.name} missing keystore.properties.template"
        text = _read(template)
        assert "storeFile=" in text
        assert "storePassword=" in text
        assert "keyAlias=" in text
        assert "keyPassword=" in text
        assert "NEVER committed" in text or "never committed" in text


def test_build_gradle_has_signing_config_with_env_fallback():
    for app in (DRIVER, PASSENGER):
        gradle = _read(app / "android" / "app" / "build.gradle")
        assert "signingConfigs" in gradle
        assert "LIVERYOS_KEYSTORE_PATH" in gradle
        assert "LIVERYOS_STORE_PASSWORD" in gradle
        assert "LIVERYOS_KEY_ALIAS" in gradle
        assert "LIVERYOS_KEY_PASSWORD" in gradle
        assert "keystore.properties" in gradle
        # graceful debug fallback
        assert "debug.keystore" in gradle or "androiddebugkey" in gradle
        # release buildType wired to signing config
        assert "signingConfig signingConfigs.release" in gradle


def test_gitignore_blocks_keystore_and_properties():
    for app in (DRIVER, PASSENGER):
        gi = _read(app / ".gitignore")
        assert "keystore.properties" in gi
        assert "*.keystore" in gi or "*.jks" in gi
        assert "fastlane/report.xml" in gi or "fastlane" in gi


def test_fastlane_android_fastfile_has_build_beta_deploy_lanes():
    for app in (DRIVER, PASSENGER):
        fastfile = app / "android" / "fastlane" / "Fastfile"
        assert fastfile.exists(), f"{app.name} missing android/fastlane/Fastfile"
        text = _read(fastfile)
        assert "lane :build" in text
        assert "lane :beta" in text
        assert "lane :deploy" in text
        assert "upload_to_play_store" in text


def test_fastlane_metadata_has_en_us_and_pt_pt():
    for app in (DRIVER, PASSENGER):
        for locale in ("en-US", "pt-PT"):
            meta_dir = app / "android" / "fastlane" / "metadata" / "android" / locale
            assert meta_dir.exists(), f"{app.name} missing metadata/{locale}"
            assert (meta_dir / "title.txt").exists()
            assert (meta_dir / "short_description.txt").exists()
            assert (meta_dir / "full_description.txt").exists()
            title = _read(meta_dir / "title.txt")
            assert title.strip()
            short = _read(meta_dir / "short_description.txt")
            assert short.strip()
            full = _read(meta_dir / "full_description.txt")
            assert full.strip()


def test_ios_export_options_plist_exists():
    for app in (DRIVER, PASSENGER):
        plist = app / "ios" / "ExportOptions.plist"
        assert plist.exists(), f"{app.name} missing ios/ExportOptions.plist"
        text = _read(plist)
        assert "app-store" in text
        assert "provisioningProfiles" in text


def test_fastlane_ios_fastfile_has_beta_and_release_lanes():
    for app in (DRIVER, PASSENGER):
        fastfile = app / "ios" / "fastlane" / "Fastfile"
        assert fastfile.exists(), f"{app.name} missing ios/fastlane/Fastfile"
        text = _read(fastfile)
        assert "lane :beta" in text
        assert "lane :release" in text
        assert "upload_to_testflight" in text
        assert "upload_to_app_store" in text
