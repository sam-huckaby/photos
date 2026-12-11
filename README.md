# photos

A private family photo library: Rust server, web gallery, native iPhone and Android backup clients, and a scoped integration API.

**Early first-pass software. Do not make it the only copy of irreplaceable media.** Device background behavior, real edited Live Photo exports, Linux/exFAT durability, and production recovery must pass the acceptance checklist before migration.

## Run the local demo

Prerequisites: Rust (Linux releases pin 1.100.1), Node 22.12+ within 22.x or Node 24+, npm, Python 3.11+, FFmpeg/ffprobe 8+ (including HEIF tile-grid support).

```sh
python3 scripts/prototype.py --serve --port 8090
```

Open **http://127.0.0.1:8090**. The script uses a project-local PostgreSQL 18 cluster and the separate `data/prototype/` directory. Credentials are in `data/prototype/access.json` (mode 0600). It copies private fixtures without altering their sources. The previous SQLite demo is preserved, but the current server does not open SQLite catalogs. PostgreSQL and pgvector must be installed locally; see `scripts/postgres.py`.

The 37 local fixtures consist of Portal Clock JPEGs and Downloads HEICs/MP4s. These are personal media, **not redistributable project assets**. No genuine Live Photo pair has been established from these files; do not invent one from matching filenames.

To serve an already initialized demo:

```sh
python3 scripts/prototype.py --no-build --serve --port 8090
```

The default production reserve is **50 GiB**; the explicit demo override is 1 GiB. Server defaults bind loopback only. The compiled web app is served by Rust; Node is not required at runtime.

## What is here

### Libraries and existing folders

Use **New library** beside the library selector, then **Library settings** to rename it, add existing users, and configure source folders. Each account still receives its own private library; membership in a joint library does not share other libraries.

An administrator who owns the library can add folders only beneath server-approved roots, configured at startup with `PHOTOS_INGEST_ROOTS=/mnt/Media` (colon-separated roots) or repeated `--ingest-root` options. No roots are approved by default. Source folders must be canonical, non-overlapping trees separate from managed originals, application state, and cache.

**Add folder and scan → review inventory → Start indexing.** Indexing reads files in place, recursively, without copying or rewriting them. Progress survives browser closure and server restart and appears in Library settings and **Settings → Processing and Imports**. Pause/resume/retry/cancel are available. Use **Scan folder** again for new files; continuous watching is not implemented.

For indexed assets, an explicit Trash action moves the resource set into `<source>/.photos-trash/<library-id>/<asset-id>/` with same-filesystem, no-overwrite renames and a durable recovery journal. Restore uses the original paths and refuses collisions. Indexed trash is **not automatically deleted after 30 days**; manually emptying its files makes them unrestorable. Managed uploads retain their separate thirty-day policy.

Full CLI snapshots include configured source trees, sidecars and `.photos-trash`.
Stop Photos and external source writers for a coherent snapshot; independent
backup/restore acceptance is still required. Indexing is not an independent backup.

| Path | Purpose |
|---|---|
| `server/` | Axum API, SQLx/PostgreSQL, Rust geographic queries, durable upload/job state, storage, import CLI |
| `web/` | React/TypeScript gallery, bulk selection, albums, archive, tags, metadata, map, ZIP export, settings |
| `ios/` | SwiftUI client with Photos access, durable ledger, background transfers |
| `android/` | Kotlin/Compose client with MediaStore, SQLite ledger, WorkManager |
| `integrations/slideshow/` | Album-scoped clock/frame adapter with an offline cache |
| `scripts/` | Demo setup, restore, tests, dependency inventory |
| `docs/` | API contract, operations, security, acceptance and limitations |

## Development and tests

For real indexed folders on an installed server, use the supported
[source-root approval workflow](docs/source-roots.md), not manual environment
edits. It preserves the demo root and applies matching service/maintenance
permissions without registering or indexing media automatically.

Library owners can transfer photos or delete a library through Library settings.
Managed Trash is now automatically purged after 30 days; indexed Trash requires
explicit emptying. Review [library deletion and rollout](docs/library-deletion.md)
before deploying, especially existing Trash already eligible for cleanup.

Run `make` for the familiar build/publish/server-management commands:

```sh
make build
make test-tools
make publish MESSAGE="Describe the reviewed change"
# On the installed server, as your normal user:
make deploy-preview
make update
make status
make logs
make rollback
```

See [the Make workflow](docs/make-workflow.md) for the stopped-writer requirement,
full pre-migration snapshot, schema-aware recovery, and reusable checkout-local
build outputs. No server deployment or publication occurs merely by running `make`.

```sh
python3 scripts/check.py
cargo fmt --check
cargo clippy --all-targets -- -D warnings
npm ci --prefix web
npm test --prefix web
npm run build --prefix web
python3 -m unittest discover -s scripts -p 'test_*.py'
```

To run the private real-media decoder/integrity test explicitly:

```sh
python3 scripts/check.py --test media -- --ignored
```

After compiling the backend/web and supplying the private demo fixtures:

```sh
npm run test:e2e --prefix web
```

Browser tests use an installed Google Chrome and an isolated disposable database, not the interactive demo. Test screenshots and traces remain local and ignored. They may contain personal photos or short-lived demo credentials.

iOS:

```sh
cd ios
swift test
python3 generate-project.py
xcodebuild -project Photos.xcodeproj -scheme Photos -sdk iphonesimulator \
  -derivedDataPath DerivedData CODE_SIGNING_ALLOWED=NO build
```

Open `ios/Photos.xcodeproj` to choose your signing team and a device. Physical installs, provisioning, and App Store submission are separate deliberate steps. Both native clients require a trusted **HTTPS** private server origin; the loopback HTTP web demo is not a mobile provisioning solution.

Android:

```sh
cd android
# Set JAVA_HOME to a JDK 17 installation and ANDROID_HOME to your SDK.
./gradlew :app:assembleDebug :app:testDebugUnitTest
```

The APK is `android/app/build/outputs/apk/debug/app-debug.apk`. It is a development build, not a signed release or publication.

## Policies

- Phone deletion never deletes server data.
- Server deletion creates thirty-day trash and suppresses automatic device re-upload.
- Changed phone renditions become a new version; previous versions are retained for thirty days.
- Retention is currently an **explicit offline CLI operation**, not an automatically enabled timer.
- “Stored on server” means all required resources are verified, not merely that a thumbnail exists.
- Independent-backup status is never inferred from successful uploads.
- Media processing is one bounded worker, with dimension limits, subprocess deadlines, and a bounded cache.
- No face recognition, semantic search, public sharing, or automatic phone-space cleanup.

Read [operations](docs/operations.md), [API](docs/api.md), [security](docs/security.md), and [acceptance/limitations](docs/acceptance.md) before using real media.

The machine-readable API is `docs/openapi.json`; regenerate it with `python3 scripts/openapi.py`. After starting the demo, `python3 scripts/validate-demo.py` verifies local fixture provenance, completed previews, compact catalog responses, and the slideshow adapter's online/offline behavior. Completed checks and remaining gates are recorded in [validation](docs/validation.md).
