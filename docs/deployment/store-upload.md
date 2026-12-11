# Store Upload Guide — LiveryOS Mobile Apps

End-to-end checklist for publishing the **Driver** and **Passenger** Flutter apps
to Google Play and the App Store.  This document is honest about what is
env-blocked (signing keys, store accounts) and what steps can be reproduced
from the repo alone.

## 1. Android — Keystore

### Generate the upload keystore (once per app)

```bash
# Driver app
keytool -genkey -v \
  -keystore liveryos-driver-upload.keystore \
  -alias liveryos-driver \
  -keyalg RSA -keysize 2048 -validity 10000 \
  -dname "CN=LiveryOS Driver, O=LiveryOS, C=PT"

# Passenger app
keytool -genkey -v \
  -keystore liveryos-passenger-upload.keystore \
  -alias liveryos-passenger \
  -keyalg RSA -keysize 2048 -validity 10000 \
  -dname "CN=LiveryOS Passenger, O=LiveryOS, C=PT"
```

> **NEVER commit the `.keystore` or `.jks` files.** They are listed in
> `.gitignore` and must live in a password manager or CI secret store.

### Wire the keystore into the build

Each app has `android/keystore.properties.template`. Copy it to
`keystore.properties` (which is git-ignored) and fill in the paths:

```properties
storeFile=/absolute/path/to/liveryos-driver-upload.keystore
storePassword=YOUR_STORE_PASSWORD
keyAlias=liveryos-driver
keyPassword=YOUR_KEY_PASSWORD
```

The `build.gradle` reads these values **or** falls back to CI environment
variables:

| CI env var | Overrides |
|------------|-----------|
| `LIVERYOS_KEYSTORE_PATH` | `storeFile` |
| `LIVERYOS_STORE_PASSWORD` | `storePassword` |
| `LIVERYOS_KEY_ALIAS` | `keyAlias` |
| `LIVERYOS_KEY_PASSWORD` | `keyPassword` |

If neither the properties file nor the env vars are present, the build falls
back to the debug keystore — this lets CI build an unsigned APK for testing
without exposing real secrets.

## 2. Google Play Console Setup

1. Create a Google Play Developer account (one-time $25 fee).
2. Create two applications:
   - `os.livery.driver` — LiveryOS Driver
   - `os.livery.passenger` — LiveryOS
3. In **Setup > App integrity**, enable **Play App Signing** and upload the
   public key certificate from your keystore:
   ```bash
   keytool -export -rfc \
     -keystore liveryos-driver-upload.keystore -alias liveryos-driver \
     -file upload_certificate_driver.pem
   ```
4. Fill in store listing metadata using `fastlane/metadata/android/` (en-US and
   pt-PT are pre-filled with product-accurate placeholders).
5. Upload screenshots and feature graphic (not in repo — marketing asset).

## 3. App Store Connect Setup

1. Enroll in the Apple Developer Program (annual fee).
2. Register bundle IDs:
   - `os.livery.driver`
   - `os.livery.passenger`
3. Create distribution certificates and provisioning profiles (manual signing).
4. In `ios/ExportOptions.plist`, update `teamID` and provisioning profile names
   to match your Apple Developer Team.
5. Create apps in App Store Connect and link the bundle IDs.

## 4. fastlane Lanes

### Android

```bash
cd apps/driver_flutter/android
fastlane build   # assembleRelease
fastlane beta    # bundleRelease + upload_to_play_store (internal track)
fastlane deploy  # promote internal -> production
```

Same commands work in `apps/passenger_flutter/android`.

### iOS

```bash
cd apps/driver_flutter/ios
fastlane beta    # build + upload_to_testflight
fastlane release # build + upload_to_app_store (manual release gate)
```

Same commands work in `apps/passenger_flutter/ios`.

## 5. CI Integration (GitHub Actions / GitLab CI)

A minimal workflow skeleton:

```yaml
- name: Build Android release
  env:
    LIVERYOS_KEYSTORE_PATH: ${{ secrets.LIVERYOS_KEYSTORE_PATH }}
    LIVERYOS_STORE_PASSWORD: ${{ secrets.LIVERYOS_STORE_PASSWORD }}
    LIVERYOS_KEY_ALIAS: ${{ secrets.LIVERYOS_KEY_ALIAS }}
    LIVERYOS_KEY_PASSWORD: ${{ secrets.LIVERYOS_KEY_PASSWORD }}
  run: |
    cd apps/driver_flutter/android
    fastlane build
```

Store the keystore file as a base64-encoded secret:
```bash
base64 -w 0 liveryos-driver-upload.keystore | pbcopy
```

## 6. What is env-blocked (honest list)

The following cannot be reproduced from the repo alone and require real
accounts/credentials:

| Item | Why blocked | How to obtain |
|------|-------------|---------------|
| Android upload keystore | Signing identity — protects against impersonation | Generate locally, store in password manager |
| Google Play Developer account | Paid account with legal identity verification | [play.google.com/console](https://play.google.com/console) |
| Google Play service account JSON | API access for fastlane | Play Console > API access |
| Apple Developer account | Paid membership required for distribution | [developer.apple.com](https://developer.apple.com) |
| Apple distribution certificate + private key | Code-signing identity | Xcode or Apple Developer portal |
| Provisioning profiles | Tied to Apple Team ID and bundle ID | Xcode or Apple Developer portal |

## 7. Pre-flight checklist before every release

- [ ] `flutter analyze` clean in both apps
- [ ] `flutter test` passes in both apps
- [ ] Version bumped in `pubspec.yaml`, `build.gradle`, and `Info.plist`
- [ ] Changelog entry in `fastlane/metadata/android/*/changelogs/<versionCode>.txt`
- [ ] Screenshots updated (if UI changed)
- [ ] Beta track smoke-tested on a real device (Android) / TestFlight (iOS)
- [ ] Privacy policy URL live and linked in both stores
- [ ] Country availability matches active markets (PT, NG)
