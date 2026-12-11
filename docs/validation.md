# Local validation — December 9, 2026

This is a **local macOS development validation**, not a production certification.

## Catalog-only update safeguard — December 11, 2026

- `make update` and same-schema rollback now checkpoint only PostgreSQL before
  activation/migrations. No media/source/Trash/cache tree is traversed or copied.
  Explicit full backups and ingestion are unchanged. Checkpoints do not count
  as full-media backup receipts; existing snapshots are retained.
- `PHOTOS_NATIVE_CHECKPOINT_TEST=1 make test-tools`: **134 tests passed**, including
  real local PostgreSQL dump/restore acceptance with the actual migrations and a
  pending source-operation journal. The test used two disposable databases and
  deliberately unavailable media; neither database was retained.
- Tests cover storage reserves, failed dump/archive validation, live process
  locks, existing destination preservation, corrupt/stale/incomplete checkpoints,
  first update using the candidate Python helper before any application binary,
  legacy full-snapshot validation, migration guards and interrupted recovery.
- Ubuntu systemd execution remains operator acceptance, not locally proven.
  No deployment, publication, real-media registration or source activation ran.

## Operational source-root configuration — December 11, 2026

- Added explicit `make source-preview`, `source-add` and `source-recover` commands.
  Approvals extend the demo allowlist, bind mount type/target/UUID, and update only
  Photos' service/environment/guard and protected receipts. Backup/update
  maintenance tasks inherit the same source read/write policy.
- **123 Python tooling tests**, **64 PostgreSQL system integration tests**,
  **6 Rust unit tests**, **1 web unit test**, and **18 Chrome E2E tests** passed.
  Rust formatting/strict Clippy, web build and release build passed. Existing
  non-fatal SQLite fixture, web bundle-size and local LLVM stripping warnings
  remain. Optional actual CLIP tests were skipped and private media acceptance
  was not rerun.
- New fixtures cover multiple roots, scan-only approval/write upgrade, missing
  or changed mounts, symlinks/overlap/identity aliases, preservation of credentials
  and originals, exact Photos-only unit targeting, interrupted installation,
  preservation of outside edits, guarded rollback versus forward completion
  when new sources have been registered, and restrictive/permissive umasks.
- The standalone probe exercises real local file flush/byte checks and uses a
  simulated Linux no-overwrite syscall in local tests. Systemd, host UUID checks
  and private-device/bind-namespace behavior are mocked—not claimed as Ubuntu or
  real exFAT evidence. The operator must run the full-profile probe and copied-
  sample Trash/Restore acceptance on Ubuntu before relying on real-source writes.
- No server approval, deployment, real-folder registration/indexing, mount/ACL/
  ownership change, package install or unrelated application restart occurred.
  See [source-roots.md](source-roots.md) for activation and recovery. Full
  explicit full-media backups copy registered trees; routine updates now use
  catalog-only checkpoints (see the Make workflow).

## Library lifecycle and automatic managed Trash — December 11, 2026

- Implemented owner-only transfer/delete, durable library states and operation-
  scoped cancellation, manual indexed Trash emptying, and automatic 30-day
  managed Trash cleanup. Transfers preserve absolute paths and checksums;
  permanent deletion journals unlink intent and protects shared references.
- Validated with disposable PostgreSQL databases/schemas and copied/generated
  media: **63 system integration tests**, **6 Rust unit tests**, **103 Python
  tooling tests**, **1 web unit test**, and **17 Chrome E2E tests** passed.
  Actual CLIP integration/browser tests were skipped; the private media acceptance
  test was not rerun. This feature does not establish real-filesystem power-loss
  safety, phone backup reliability or independent/off-site recovery.
- Browser coverage includes the delete choices, dismissing without action,
  upload, persisted Deleting state after reload, cancellation and transfer to a
  newly created library. Existing gallery/source-ingestion checks passed too.
  The ingestion close/reopen test now waits for server acceptance of the durable
  job before closing, rather than potentially cancelling an unacknowledged POST.
- The upload test exposed a pre-existing CSP/WASM mismatch. Allowed bundled
  WebAssembly compilation (`wasm-unsafe-eval`) for the existing hash-wasm upload
  dependency, without enabling JavaScript `unsafe-eval`.
- Rust formatting, strict all-target Clippy, web build and release build passed.
  Existing non-fatal SQLite fixture warnings, web chunk-size warning and local
  rust-objcopy/libLLVM stripping warning remain.
- Migration 6 needs Ubuntu copied-library acceptance before real adoption.
  `make deploy-preview` reports pre-existing eligible managed Trash using only
  old-schema columns. Review before deployment: automatic cleanup applies to
  ordinary managed Trash too, while backups/snapshots remain untouched.
- No project publication, server deployment, real-library deletion, system timer
  installation or changes to unrelated applications were performed.

## Ubuntu procfs/service-profile follow-up — December 11, 2026

- The operator reported ffprobe/bwrap working as `photos` outside systemd.
  Their minimal transient-unit A/B test failed at mounting `/newroot/proc` with
  `ProtectKernelTunables=yes` and succeeded with `no`, with NoNewPrivileges
  enabled in both cases. No AppArmor denials were reported.
- Corrected only the Photos service/transient profile: disabled the conflicting
  outer proc/tunable mount masks and restored read-only sysfs explicitly. Other
  profile controls and mandatory bwrap command construction are retained.
- Added a full-profile version-only server probe and a guarded replacement for
  an incomplete, pre-schema stage. Local tests cover refusal after initialization,
  changed shared nginx/schema/coordinator, failed probes and interrupted staging;
  the old verified release is retained without edits.
- This records operator-provided partial-profile evidence, not an assistant-run
  Linux sandbox acceptance test. The complete corrected profile, JPEG decode,
  HEIC/video fidelity and namespace enforcement still require server execution.

## Web-first deployment preparation — December 10, 2026

- Added full indexed-source snapshots and isolated restores: complete nested
  files/sidecars/empty directories/Trash, source/ingestion/move catalog rows,
  explicit empty approved root mappings, rehashed bytes and rebound path/device/
  inode provenance. Interrupted moves, missing/changed roots, symlinks/special
  files, corrupt snapshots and overlapping/aliased storage fail closed.
- Snapshots preflight conservative source/managed/database space estimates,
  recheck file capacity, bound native dump connection/lock/runtime waits, verify
  source and backup inventories, flush metadata/markers, and record successful
  snapshot receipts without claiming independent protection.
- Added persistent global/account login cooldowns, offline password-reset/token
  revocation, operations-only monitor credentials, minimal readiness, protected
  operational health and a read-only snapshot-age monitor.
- Same-path source mount recovery has an explicit offline checksum-verification
  dry run and `--execute` gate; mismatched bytes and unfinished moves refuse it.
- Added allowlisted deterministic source/web bundling, Linux ELF/inventory
  checks, versioned staging, process-lock/fresh-snapshot activation and
  newer-database-schema rollback refusal. Artifacts exclude host binaries,
  models, media, databases and credentials by default.
- Added fail-closed Linux bubblewrap command construction for media parsers and
  an optional separate read-only-cache inference namespace. nginx/systemd
  examples include restricted paths, credential/capability log protection and
  explicit resource limits. Neither Linux namespace has been executed here.
- Passed 6 Rust unit + 47 PostgreSQL system tests, 13 Python tests, all 17 Chrome
  E2E tests, TypeScript/web build/unit checks and Rust formatting/Clippy. Separate
  ignored tests passed on all 37 private media fixtures and the actual CLIP
  worker (including reload and resource-failure behavior).
- Updated the local demo on port 8090 after taking a native pre-migration dump.
  Asset/resource/library/membership/album records and existing visual opt-in
  settings compared unchanged; all 37 verified original resources rehashed.
  Live readiness/health passed. The monitor correctly warned about the absence
  of a recent full application snapshot rather than treating the local catalog
  audit dump as an independent backup.
- Docker CLI is present but its local engine is not running. No Linux build,
  distro package installation, actual bubblewrap execution, exFAT test, home-
  server connection/change, real-collection adoption, mobile build or publication
  was performed. Linux/server acceptance remains required.

The ordered operator checklist and exact remaining host-side gates are in
[`server-handoff.md`](server-handoff.md). The local package is a private
source/web build input, **not** a Linux-ready binary or production certification.

## Optional visual search — December 10, 2026

- Enablement now opens a confirmation modal explaining background indexing,
  resource use and local privacy, with Cancel focused by default. Browser coverage
  verifies Cancel, Escape and the close button send no enable request and leave
  indexing disabled; explicit confirmation sends one enable request. All 17
  Chrome E2E tests, the web unit test and production build passed after this change.
- Added offline CLIP ViT-B/32 text/image inference in a separate Python CPU
  subprocess, with verified pinned local artifacts, bounded JSON IPC, inference
  timeout, RSS watchdog, idle unload and failure cooldown. No automatic model
  downloads or provider inference requests.
- Per-library owner opt-in, durable 256-preview backfill batches/cursor,
  incremental preview/rendition triggers, generation/hash invalidation,
  pause/resume/retry/disable and startup/stale-claim recovery are implemented.
- Exact pgvector ranking applies current membership, library/album token scopes,
  archive and collection filters; Trash and stale/noncurrent vectors are excluded.
  Web visual mode uses relevance order and explicit item selection, not timeline
  grouping or metadata-filter-based “select all”.
- 6 Rust unit tests and 42 PostgreSQL system tests passed in a disposable database.
  Coverage includes opt-in/producer concurrency, 600-photo bounded discovery,
  persisted jobs, stale claims, changed previews, disk reserve, invalid worker
  responses, archive/current-rendition filters and cross-library/album isolation.
- Separately ran the actual offline-worker integration test on three copied
  private previews: beach/snow/water-bottle queries, persistent vector reuse after
  model unload/reload, and an intentionally undersized 512 MiB RSS watchdog.
  Protocol fixtures in ordinary tests are not used as relevance evidence.
- All 17 Chrome E2E tests passed against a disposable catalog, including actual
  CLIP indexing of 32 photos after the initiating window closed, explicit visual
  mode, relevance ordering without date headings, safe item selection, and
  queries remaining available while indexing is paused.
- A separate quiet local run of the actual deployable subprocess on the 32 copied
  previews measured 18.6 images/second, 26 ms median text embedding, approximately
  1.04 GiB sampled peak RSS, and 2.28 seconds through its first text response.
  This includes JSON IPC but not HTTP/PostgreSQL or preview generation. It is one
  Mac CPU run, not a controlled model comparison or Linux capacity result; the
  server's background scheduler deliberately yields 500 ms between photos.
  Private detailed results are ignored under `data/visual-worker-benchmark-final.json`.
- TypeScript/production build, web unit test, 8 Python tests, Rust formatting and
  Clippy with warnings denied passed. The existing non-blocking >500 kB web chunk
  warning remains.
- Prepared the verified local model under ignored `data/visual-model/`; model
  weights, private previews, rankings and measurements remain ignored. Dependency
  inventory includes the isolated Python environment and an explicit unresolved
  exact-checkpoint licensing review; this is not release/distribution approval.
- Updated the local demo on port 8090 with the model configured but every library
  still disabled. Took a pre-update native catalog dump, compared existing
  asset/resource records unchanged after migration and reverified all 37 original
  resources by SHA-256. No approved ingestion roots were enabled.

This is photos-only nearest-neighbor search, not calibrated object detection.
No Linux-server benchmark, production deployment, real-collection adoption,
phone installation or publication was performed. Hard OS-level isolation,
representative large-library/server load and release licensing remain separate
gates; see `visual-search.md` and `acceptance.md`.

## PostgreSQL prototype — December 10, 2026

- 4 Rust unit tests and 24 PostgreSQL system tests passed using a disposable test database.
- New coverage includes bulk album lifecycle/archive, cross-family bulk authorization, date-line geographic queries and album-token isolation, verified ZIP bytes and token revocation.
- 5 Chrome end-to-end tests passed against a disposable PostgreSQL schema: media filtering, album controls/covers, bulk favorite/archive/trash/restore, metadata/location editing, opt-in external map requests, and mobile integration settings.
- TypeScript/production build, web unit test, Rust formatting/Clippy (warnings denied), and all 6 Python tests passed.
- Separate PostgreSQL prototype seeded under `data/prototype/`: 37 originals verified, no source media modified. Legacy SQLite demo remains untouched.
- Dependency license inventory regenerated in `docs/dependencies.json`; this is not distribution approval.
- PostgreSQL private-media test passed across all 37 fixtures, including full HEIC grids and unchanged original bytes.

The December 9 resource measurements and native build results below describe the earlier SQLite pass, not fresh PostgreSQL benchmarks or native-device acceptance.

### Timeline and map follow-up

- All 7 Chrome end-to-end tests, the web unit test, and TypeScript/production build passed.
- Added a right-edge date scrubber with year/month ticks, drag date labels, keyboard navigation, and mobile layout.
- Browser coverage forces two-item pages and verifies jumps to unloaded dates, newest/oldest order, and unchanged active filters/counts.
- OpenStreetMap requests now override referrer policy only on tile images, sending the origin while keeping photo paths/tickets private.
- Tile tests intercept provider requests (no automated traffic to OSM) and verify origin-only Referer, successful rendering, 403 fallback, and retry. This does not establish third-party uptime or remove any provider-side IP block.

### Viewport photo list follow-up

- Replaced the map's manual nearby/radius list with a paginated “Photos in view” list that refreshes after pan/zoom, including low zoom levels. Markers and the first page update together; requests/pages from older viewports are canceled and ignored.
- All 8 Chrome end-to-end tests passed, including automatic list refresh, pagination reset, empty results, stale responses, and tile privacy/failure behavior.
- 4 Rust unit tests and 25 PostgreSQL system tests passed. New viewport tests cover ordinary/world/date-line bounds, pagination without duplicates, exact counts, missing GPS, trash, invalid bounds, album-token scope, and cross-family isolation.
- TypeScript/production build, web unit test, Clippy (warnings denied), and all 6 Python checks passed. No production deployment or user-library reset.

### Settings tabs follow-up

- General is the first/default tab and contains storage, tokens/devices, and family accounts. Processing and Imports contains import progress, processing errors/jobs, refresh, and retry controls.
- All 9 Chrome end-to-end tests passed. New coverage checks tab visibility/default, preserved form drafts, keyboard navigation, narrow-screen tabs, and processing refresh/retry behavior.
- TypeScript/production build and web unit test passed. Updated bundle is served by the local prototype without a backend restart.

### Gallery end spacing follow-up

- Trailing space is calculated from the gallery viewport and final date group's height, allowing the final date heading to reach the top without hiding its photos.
- Scroll/date tracking uses the actual offset instead of the previously rendered virtual range, avoiding stale labels after large scroll jumps.
- Added browser coverage for reaching the scrubber endpoint through ordinary scrolling at desktop/mobile/tall viewport sizes and in oldest-first order.
- All 10 Chrome end-to-end tests passed.
- TypeScript/production build and web unit test passed.

### Default map backgrounds follow-up

- OpenStreetMap tiles now load by default with no checkbox on the map. Settings → General → Map contains the per-browser preference and privacy note.
- The preference persists across reloads; disabled backgrounds do not request tiles, while markers and viewport listings remain available. Tile failures retain the fallback and offer an explicit Retry button.
- Browser coverage checks default rendering, saved disable/re-enable behavior, absence of the old map checkbox, origin-only Referer, and failure/retry. All browser tile requests are intercepted so tests do not send automated traffic to OSM.
- All 11 Chrome end-to-end tests passed.
- TypeScript/production build and web unit test passed.

### API archive filtering follow-up

- Asset listings and random/slideshow requests now omit archived assets by default, including explicit album filters and implicit album-token scope. `include_archived=true` includes both states; `archived=true` remains archived-only.
- Web album/favorites/trash views explicitly opt in. Album associations/counts and direct asset authorization are unchanged. Geography retains its separate archived-inclusive behavior.
- 4 Rust unit tests and 26 PostgreSQL system tests passed. New coverage checks default/explicit exclusion, inclusion, archived-only precedence, scoped-token isolation, pagination, timeline counts, and filter-based bulk actions.
- All 12 Chrome end-to-end tests passed, including archived assets remaining visible in web albums/favorites and restorable from trash.
- Rust formatting/Clippy, TypeScript/production build, web unit test, and all 6 Python checks passed. OpenAPI regenerated; local PostgreSQL demo restarted without resetting its data.

### Trash browsing follow-up

- Trash now shows the 30-day restoration/cleanup notice and defaults to Deleted date grouping, with a Capture date toggle. Newest/oldest order, date buckets, date filters, cursor seeks, and filtered selections share the chosen `date_basis`.
- Retained Trash thumbnails and still previews are visible to users with restore permission. Original/resource downloads and playback require restore; read-only tokens cannot use new or pre-deletion tickets to access Trash previews. Cleanup removes retained previews along with expired originals.
- 4 Rust unit tests and 28 PostgreSQL system tests passed. New coverage verifies deletion-date ties/pagination, date buckets/ranges, filtered restore, preview authorization and old tickets, cross-family isolation, direct resource guards, and retention cleanup.
- All 13 Chrome browser tests passed, including notice/toggle, matching date-scrubber jumps, real thumbnail/still-preview rendering in Trash, mobile controls, and both viewer/bulk restore.
- TypeScript/production build, web unit test, Rust formatting/Clippy, and all 6 Python checks passed. API documentation, TypeScript filter types, and generated OpenAPI describe `date_basis` and Trash preview access. Local demo restarted with its data preserved.

### Left-side timeline layout follow-up

- Moved the date scrubber to the gallery's left edge and removed the right-hand gutter, so the scrolling photo area reaches the right edge. Date tooltips open toward/over the photos.
- All 13 browser tests passed, with new desktop/mobile/tall viewport assertions checking left-side placement, right-edge gallery alignment, tooltip direction, and unchanged end-of-timeline scrolling. Existing keyboard/drag seeking tests remain green.
- TypeScript/production build and web unit test passed. The local server serves the updated bundle without a restart.

### Right-side scrubber and wide-margin scrolling follow-up

- Returned the date scrubber to the right, with its tooltip opening left toward the photos. Desktop/mobile placement and date seeking remain covered.
- Vertical wheel input over either wide-screen margin beside the gallery scrolls the existing gallery without expanding the image area. Native image-area scrolling is not doubled; dialogs, sidebar, nested scrollable panels, browser zoom, and horizontal/Shift scrolling are excluded. The listener is removed when leaving the gallery.
- All 14 Chrome browser tests passed. New coverage uses a 3400px-wide viewport and exercises both margins in both directions, native gallery scrolling, sidebar/viewer isolation, and navigation to Settings.
- TypeScript/production build and web unit test passed. Updated local bundle requires only a browser refresh.

### Library configuration, joint membership, and in-place indexing

- Added New library and per-library settings, owner/contributor membership, admin/owner source-folder registration restricted to startup-approved roots, and persistent scan → review → index jobs with progress and pause/resume/retry/cancel.
- Source indexing is recursive and read-only, skips symlinks/unsupported files/trash, preserves bytes, and uses checksums/path provenance to skip unchanged files without creating duplicate assets. Missing/replaced source roots never trigger catalog deletion.
- Explicit indexed Trash/Restore moves use source-local trash, same-filesystem no-overwrite renames, directory/file flushes, and a PostgreSQL recovery journal for complete resource sets. Indexed originals/previews never enter automatic managed retention. Upload deduplication cannot borrow indexed paths.
- 4 Rust unit tests and 35 PostgreSQL system tests passed. New checks cover nested files/sidecars, read-only byte integrity, pause/resume/restart, rescans, symlink exclusion, allowlist/overlap restrictions, low-space stops, mount replacement, changed external bytes, membership/revocation, synthetic resource-set moves, restore collisions, manual trash clearing, retention exclusion, and interrupted-rename recovery.
- All 15 Chrome browser tests passed. The new end-to-end test creates/shares a library, scans/reviews/indexes copied JPEG fixtures, closes the page and logs back in, checks persisted progress in both library/settings screens, and verifies source-byte equality after physical Trash/Restore.
- Private 37-file media integrity/HEIC preview test passed. Rust formatting/Clippy, TypeScript/production build, web unit test, six Python tests, OpenAPI regeneration, and dependency inventory completed. Vite reports a non-blocking >500 kB chunk warning.
- Test filesystem moves used disposable copies only. Local PostgreSQL prototype restarted with no approved ingestion roots and no real-media indexing/deployment. Existing local libraries/media were preserved.
- Limits: explicit rescans (no watcher), immutable source roots, no automatic external-edit/rename reconciliation or source pairing, no owner transfer/read-only member roles, and no portable indexed-source backup/restore. The backup CLI refuses external sources rather than omitting their files/journals; independent coordinated PostgreSQL + source/trash backups are required. Linux/exFAT interruption/flush testing remains an acceptance gate.

## Completed checks

| Check | Result |
|---|---|
| Rust backend/system tests | 20 passed |
| Private real-media test | Passed across all 37 fixtures |
| Rust formatting and Clippy | Passed, warnings denied |
| Web TypeScript/production build | Passed |
| Web unit test | Passed |
| Chrome browser end-to-end tests | 3 passed |
| Swift ledger/security-origin unit tests | 3 passed |
| iOS simulator app build | Succeeded, no production signing |
| Android debug APK build | Succeeded |
| Android JVM unit tests | 4 passed |
| Python restore/contract/SQL-binding checks | 6 passed |
| npm dependency audit | No reported vulnerabilities at validation time |
| Source fixture checksums | All 37 local copies match Portal Clock/Downloads sources |
| Demo import | 37 assets, all originals verified |
| Demo preview processing | 37 completed jobs, zero failures |
| Clock adapter | Five previews cached; offline fallback preserved their bytes |

The media test verifies complete HEIC grid reconstruction, preview size bounds, compact catalog metadata, and unchanged imported original bytes. Synthetic Live Photo tests prove complete-resource finalization and reviewed pairing, **not real Apple export fidelity**.

System tests include cross-family isolation, album tokens, original-video scope enforcement, ticket revocation, resumable chunks, hash failures, interrupted rename recovery, pending disk reservations, rendition replacement, retention/shared blobs, and an actual CLI full-backup → restore → original-byte check.

Browser tests exercise real demo media, filtering, metadata, favorites, trash/restore, token creation, and a narrow mobile layout. They use an isolated disposable database. Screenshots/traces remain under ignored local directories.

## Local resource sample

After processing the 37-file demo:

- Preview cache: **12,396,770 bytes**, approximately 11.8 MiB.
- API parent process RSS: **78.0 MiB**.
- Twenty-five catalog requests: median **2.22 ms**, p95 **32.85 ms**.

These are debug-build samples on this Mac with other tests running. RSS excludes browsers and media subprocesses; this is **not** a peak decoding/transcoding measurement or a home-server performance promise. The raw local summary is ignored at `data/validation-summary.json`.

Catalog optimization removed repeated HEIC metadata parsing from listings and added timeline/hash/queue indexes. Cache accounting scans once at startup and tracks subsequent writes instead of scanning the whole cache for every preview.

## Still unverified

- Physical iPhone/Android permissions, edited-media fidelity, background scheduling, termination/reboot recovery, iCloud-only media, and VPN transitions.
- Real Live Photo paired-resource fidelity on an iPhone.
- Linux binary/deployment behavior and real exFAT flush/rename/power-loss behavior.
- Production-scale ingestion, peak codec memory, sustained performance, and independent off-site backup operations.
- Release signing, store privacy requirements, publisher registration, device installation, and publication.

See `acceptance.md` for the complete gate list. No home-server deployment or real-photo migration was performed.
