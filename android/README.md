# Native Android backup client

Kotlin, Compose, MediaStore, SQLite, WorkManager. Minimum SDK 28; target/compile SDK 35.

The app copies accessible photos/videos into a bounded one-item-at-a-time export workflow, hashes them, and uploads resumable chunks only when the private HTTPS server is reachable. Newer Android versions use MediaStore generation markers for edit detection; older devices fall back to modified time and size, which can miss unusual same-size, same-second edits. There is no cloud-only Google Photos API integration.

The first personal library is selected at enrollment and fixed for that local ledger. Clear/rebuild app data only deliberately; that also changes device identity. Renewing credentials preserves the ledger.

## Development

Set `JAVA_HOME` to JDK 17 and `ANDROID_HOME` to your SDK, then run:

```sh
./gradlew :app:assembleDebug :app:testDebugUnitTest
```

Do not install APKs on a device without approval.

## Future signed releases

Application ID: `family.huckaby.photos`. Confirm this identity before the first permanent release. No production signing key has been created.

`build-release.sh` accepts `--version-code` and `--version-name` and produces the artifact shape expected by the shared Huckaby Apps publisher. It requires a permanent **local** keystore and environment-provided signing credentials; it does not generate keys or copy them to the server. Keep keystores outside this repository.

`publish-release.sh` is a thin wrapper around `~/development/app-store/publisher`. **This app is not registered with that publisher yet.** Follow its registration process and confirm the public signer SHA-256 before publishing. Do not create a per-app server helper, sudo rule, or F-Droid workspace.

No production release signing, registration, deployment, publication, or device installation has been performed. Gradle's debug APK uses its ordinary development signing identity.
