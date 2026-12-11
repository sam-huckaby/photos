# Acceptance matrix and remaining limitations

This file distinguishes implementation from proof. Passing unit tests is not proof of reliable phone backup.

## Implemented first pass

- Rust API, PostgreSQL migrations, per-user libraries, read-only album-scoped tokens. Native upload ledgers remain SQLite; legacy server SQLite data is not automatically migrated.
- Raw resumable resource uploads, SHA-256 verification, complete-asset finalization.
- Durable rendition state, change reconciliation, trash/tombstones, explicit thirty-day retention.
- Library-local deduplication for phone/web uploads with shared-resource-aware retention.
- Recursive inventory, verified safety copy, journaled same-filesystem adoption, restart and verification.
- Reviewed explicit Live Photo import pairing; multi-resource uploads.
- Bounded preview worker, EXIF/ffprobe metadata, explicit compatible-video transcoding.
- Web timeline/viewer, video playback, bulk/filter selection, album controls/covers, archive, tags, metadata/location editing, verified-original ZIP exports, trash, family/token/job/storage controls.
- Asset list/random APIs omit archived assets by default, including album-scoped tokens. `include_archived=true` opts in; `archived=true` selects archived-only. Web Albums, Favorites, and Trash explicitly opt in to retain their organization workflows.
- Trash explains separate policies: managed uploads use 30 days; indexed resources move to source-local trash until manually emptied. It defaults to deletion-date grouping, with a capture-date toggle. Ordering, date filters, buckets, and the scrubber follow the selected basis. Authorized users with restore permission can view retained thumbnails/still previews before restoring; read-only integrations, original downloads, and video playback remain blocked for trashed assets.
- UI library creation, owner-managed joint-library membership, allowlisted administrator/owner source configuration, recursive read-only scan/review/index jobs with pause/resume/retry, persistent progress across browser closure/server recovery, and explicit rescanning.
- Managed server source-root approval with persistent mount UUID/type/target,
  matching service/maintenance permissions, disposable filesystem probing and
  journaled configuration recovery. Real Ubuntu/exFAT acceptance is separate;
  see [source-roots.md](source-roots.md).
- Owner-only library transfer/deletion, durable Deleting/Transferring states,
  operation-scoped cancellation, explicit indexed Trash emptying, and bounded
  automatic managed-Trash deletion after 30 days. See [library-deletion.md](library-deletion.md).
- Indexed-file Trash/Restore uses same-filesystem no-overwrite moves and a durable resource-set journal, verifies SHA-256, preserves original paths, rejects collisions, excludes trash from scanning, and never automatically purges indexed originals.
- Settings has General (storage, tokens/devices, family accounts) and Processing and Imports tabs, with General selected initially. Tabs support keyboard navigation and preserve form drafts when switching.
- Independent spherical geographic filtering and clustering using Rust and ordinary PostgreSQL, without PostGIS. OpenStreetMap backgrounds are enabled by default and can be disabled in Settings → General → Map; the preference is stored per browser.
- Map sidebar lists geotagged photos/videos in the current viewport at every zoom, with pagination independent of cluster limits. Pan/zoom invalidates old requests and refreshes the list once movement settles.
- Right-edge date scrubber uses full-filter date buckets and cursor seeks, including dates outside loaded pages; dragging, keyboard navigation, and narrow layouts are supported. Its tooltip opens toward the photos. Wide-screen whitespace beside the centered gallery forwards vertical wheel scrolling to the gallery without widening the photos or intercepting dialogs/sidebar/independent scrolling panels. It is hidden for filename sorting.
- Gallery trailing whitespace resizes with its viewport so the final date group can reach the top and the scrubber can reach its endpoint through ordinary scrolling.
- iOS current-rendition exports, Photos discovery, persistent ledger, Keychain credentials, background upload chunks and opportunistic scheduling.
- Android MediaStore discovery, persistent ledger, encrypted credentials, WorkManager uploads.
- Slideshow adapter, consistent PostgreSQL snapshots, verified managed/indexed full-copy backup and isolated restore tooling with explicit source-root mappings.
- Optional offline CLIP visual search, owner-enabled per-library persistent preview indexing, pause/resume/retry, generation/checksum invalidation, restart recovery, and permission-filtered exact pgvector ranking. Disabled by default; separate bounded CPU inference subprocess. See `visual-search.md` for controls and explicit limits.

## Deliberate limits

- No real Live Photo pair is verified in the current personal demo fixtures. Synthetic multipart tests prove protocol behavior, not Apple export fidelity.
- Existing-file pairing is explicitly reviewed, not automatic identifier extraction.
- Imported duplicate files are initially preserved. Exact-byte storage deduplication currently happens on API upload.
- Storage deduplication does not automatically merge logical photo cards across different devices or a rebuilt phone ledger; preserving provenance can leave duplicate cards.
- Legacy imports retain unknown sidecars as standalone resources; read-only source scans skip them without modifying them. No automatic Live Photo/motion/sidecar association for source scans.
- No arbitrary folder-to-album conversion or cross-user storage deduplication. Joint libraries have owner/contributor membership, not granular read-only/editor roles or ownership transfer.
- Phone clients are backup/status apps; rich browsing remains in the web gallery.
- iOS exports the current appearance, not nondestructive editing history. Current video export may re-encode. Live Photo export fidelity needs real-device testing.
- Android backs up the representation exposed by MediaStore. Editor-private/cloud-only edits may not appear there. Embedded Android motion-photo bytes are preserved as part of the source file; motion extraction/playback is not implemented.
- No immediate-wakeup guarantee when VPN activates. iOS/Android scheduling and force-stop behavior apply.
- Expired credentials require re-enrollment; a polished renewal/reset/account-switch flow is not yet present.
- Native library destination is selected at enrollment and kept fixed once a ledger exists.
- No automatic phone deletion/free-space action.
- Managed Trash retention runs automatically inside the server after 30 days;
  indexed Trash and historical-rendition retention remain explicit maintenance.
  No system-wide timer/service or backup-retention policy is installed.
- Preview cache stops work at its budget rather than automatically evicting. Abandoned upload cleanup is not automated.
- Backup destinations/schedules/off-site encryption are not configured. API independent-protection status stays false.
- Indexed backups copy complete source trees including unknown sidecars, empty directories and source-local Trash, plus catalog/journals. They require stopped external writers and refuse symlinks, special files, missing/changed roots and unfinished moves. Restore requires explicit approved, empty, nonoverlapping new roots; filesystem permissions/ownership/xattrs and hardlink topology are not portable metadata. Real-device/filesystem restore acceptance remains outstanding.
- Source paths are immutable once registered. No continuous watcher, automatic external-edit/version reconciliation, external rename matching, root relocation/removal, or automatic recovery from manually emptied trash. Same-path mount identity changes require operator review and offline checksum-verified `rebind-source --execute`; unfinished moves must be resolved first.
- A database snapshot stores absolute resource paths; the restore tool rewrites them. Manual file relocation is unsupported.
- CLI commands require stopping the server. This trades availability for straightforward consistent maintenance.
- Persistent login cooldowns, offline password-reset/token revocation, minimal readiness and administrator-only operational health are implemented. Linux parser sandbox wrappers and guarded release tooling are supplied but not yet executed/accepted on the deployment host.
- No face recognition, OCR, video/Live Photo embeddings, editing UI, public links, or App Store/F-Droid publication. Visual search is bounded nearest-neighbor retrieval, not calibrated object detection; no ANN acceleration or pagination yet.
- Geographic distances use a mean-Earth-radius sphere, not survey-grade geodesy. Arbitrary polygon queries and reverse geocoding are not implemented.
- Bulk filter actions are capped at 100,000 matches; explicit selections at 20,000 IDs; ZIP exports at 2,000 assets and the available cache budget. ZIP creation is synchronous, not a durable export queue.

## Required before real migration

- [ ] Independently measure source bytes and current disk capacity.
- [ ] Confirm an actual independent backup and restore a sample.
- [ ] Test flush, rename, interruption, missing mount, and restart behavior on the real exFAT drive.
- [ ] Inspect real edited HEIC/JPEG, slow-motion/HDR/video, and edited Live Photo exports.
- [ ] Confirm capture times, timezones, orientation, location, and audio survive representative operations.
- [ ] Interrupt mobile uploads at each stage and reconcile after app termination/device restart.
- [ ] Exercise revoked/expired credentials, limited/revoked photo permissions, and removed local assets.
- [ ] Test iCloud-only originals with constrained device storage.
- [ ] Test VPN off/on, home Wi-Fi, cellular, locked device, low power, and OS background restrictions.
- [ ] Benchmark server peak RSS, processing throughput, cache size, disk reserve, and other hosted workloads.
- [ ] Add/review OS-level parser sandboxing and sustained authentication rate limits.
- [ ] Establish retention scheduling, off-site backup policy, and restore ownership.
- [ ] Review dependency notices, signing, app identities, icons, privacy declarations, and store requirements.

Build/test results for this development pass belong in `docs/validation.md`; do not mark these device/server checks complete based only on a successful compilation.
