# Storage, ingestion, deployment, and recovery

## Final storage layout

Production paths are an example, not an authorized deployment:

```text
/var/lib/postgresql/               PostgreSQL catalog, jobs, import journal (ext4)
/var/lib/photos/state/             process lock and application state (ext4)
/var/cache/photos/                 bounded, regenerable previews (ext4)
/mnt/Media/PhotoLibrary/            permanent originals (existing media drive)
<temporary ext4 safety directory>  verified migration copy
<independent destination>          versioned off-server backups
```

Use absolute configured paths in production. The database contains resource paths. Do not manually move storage and assume the database will follow it.

`PHOTOS_DATABASE_URL` (required), `PHOTOS_DATABASE_SCHEMA`, `PHOTOS_DATA`, `PHOTOS_ORIGINALS`, `PHOTOS_CACHE`, `PHOTOS_RESERVE_BYTES`, `PHOTOS_CACHE_LIMIT_BYTES`, `PHOTOS_REQUIRE_MARKER` configure the service. `PHOTOS_BOOTSTRAP_TOKEN` enables first-account setup only; remove it afterward. Protect configuration files and run with a dedicated service account. Keep the database URL in protected environment configuration, not command arguments. Current prototype uses PostgreSQL 18 with pgvector installed; it does not use PostGIS. Legacy server SQLite catalogs are preserved but not automatically migrated.

The importer and server hold an exclusive process lock in the state directory. **Stop the service before CLI maintenance.** This prevents cross-process writes, retention, backups, and media processing from racing each other.

Optional CLIP visual search has separate server configuration and per-library
owner opt-in. See [visual-search.md](visual-search.md) for offline model preparation,
persistent embedding jobs, resource watchdogs, backup semantics and acceptance
tests. Do not assume inference thread limits are hard CPU quotas, or that a
2 GiB service-wide memory cap accommodates concurrent model and video processing.

## Before migration

1. Verify current disk state, filesystem/mount identity, source size, and backup coverage.
2. Confirm the temporary safety copy fits on ext4 while preserving the chosen reserve.
3. Confirm originals' intended mount is present. Create its app-owned directory deliberately.
4. Initialize a marker with `photos --originals /mnt/Media/PhotoLibrary init-storage`.
5. Enable `PHOTOS_REQUIRE_MARKER=true`. A missing marker/storage directory refuses startup and writes.
6. Make sure no other program is reorganizing the source during inventory/adoption.

exFAT lacks the same permissions and crash-durability properties as ext4. File/directory flushes can behave differently; this implementation deliberately stops on flush errors rather than claiming verified durability. Real exFAT interruption testing remains required. A marker is a guardrail, not proof of physical drive identity; systemd mount dependencies provide another layer.

## Ingestion

### UI-managed read-only sources

The web **New library → Library settings** workflow is separate from the legacy offline import CLI below. Approve server roots with `PHOTOS_INGEST_ROOTS=/mnt/Media` or repeated `--ingest-root /path` flags. Only administrator owners may register a source or control ingestion. Default is no approved folders. The service account needs read access to index; it also needs directory write permission for explicitly requested Trash/Restore moves.

On the managed server deployment, use the [source-root approval commands](source-roots.md)
rather than editing the environment alone. They preserve existing roots, pin
mount identity and keep service/backup/update permissions consistent.

Configure source folders separate from managed originals/cache/state, then scan, review inventory, and explicitly start indexing. New source files stay at their existing paths; media workers write only catalog/cache data. Jobs are stored in PostgreSQL and survive browser closure/restart. Use Scan folder to rescan; no continuous watcher is installed.

Each source records directory device/inode identity. Mount loss or directory
replacement pauses/fails work without deleting assets or creating replacement
folders. Registered paths cannot be relocated. After a verified legitimate
remount, offline `photos rebind-source SOURCE_ID` checks every verified resource;
`--execute` updates the same path's identity only when all bytes still match and
no move is unfinished. Investigate the physical mount first; never edit identity
blindly. External edits remain conflicts requiring review.

An explicit indexed Trash action uses `<source>/.photos-trash/<library-id>/<asset-id>/`. This tree must not be symlinked. It stays on the source filesystem; cross-device moves are refused, never converted to copy-and-delete. Moves are planned in PostgreSQL before no-overwrite renames and verified by SHA-256; source operations recover interrupted renames, and collisions require manual review. Do not alter the operation journal. Never manually clear trash while a move is pending. Indexed trash is not automatically purged. Manual deletion makes those originals unrestorable even if cached thumbnails remain.

With the example systemd sandbox, explicitly add each chosen source to `RequiresMountsFor` and, if Trash/Restore is wanted, its own `ReadWritePaths`. Read-only indexing does not require filesystem write access. Do not broadly disable the sandbox. Use one server process per application state/catalog.

`photos backup DESTINATION --include-originals` now includes complete registered
source trees, unknown sidecars, empty directories, source-local Trash and completed
move journals. Stop Photos and all external writers. Unfinished moves, symlinks,
special files, changed sources and overlapping backup paths are refused rather
than silently omitted. Indexed metadata-only snapshots are not accepted.
`pg_dump` alone is not a media backup. Restoring indexed snapshots requires
explicit approved, empty new roots via repeated
`--source-root SOURCE_ID=/new/empty/root`; see [server-handoff.md](server-handoff.md).

### Legacy offline copy/adopt CLI

All following commands run on the server, using the same configuration.

```sh
photos import inspect /mnt/Media/existing-photos
photos import status <import-id>
photos import stage <import-id> --safety-copy /path/on/ext4/safety
```

Inspect inventories every regular file recursively, does not follow directory symlinks, hashes contents, and reports sizes, formats, duplicate groups, and unreadable files. Unknown files/sidecars are preserved and reported, not discarded.

There is no filename-based Live Photo auto-pairing. Review genuine pairs and record them **before adoption**:

```sh
photos import pair <import-id> --still relative/IMG_1234.HEIC --motion relative/IMG_1234.MOV
```

Then adopt existing originals using same-filesystem renames:

```sh
photos libraries
photos import adopt <import-id> --library <library-id> --move-files
photos import verify <import-id>
photos verify-originals
```

Moving requires a verified safety copy for every file and the same filesystem for source and managed destination. The journal records intended moves before executing them; restart the command to reconcile. After resolving a transient error, add `--retry` to clear adoption errors with valid inventory hashes.

Without `--move-files`, adoption **copies** originals. This is the demo/default mode and requires additional destination space.

Do not delete source folders, safety copies, unknown sidecars, or duplicates automatically. Cleanup is a separately reviewed operation. Folder provenance is retained as source paths; automatic folder-to-album conversion is not implemented.

## Space and performance

- Default free-space reserve: 50 GiB. Demo explicitly uses 1 GiB.
- Check whole-copy feasibility before import; recheck before each file/chunk.
- One worker processes one asset at a time; FFmpeg uses one thread for decode/filter/encode where supported.
- Request concurrency is capped at 16 before extracting up-to-8-MiB bodies.
- Media metadata output is capped at 2 MiB, images at 100 megapixels, preview outputs at 16 MiB, preview subprocesses at 120 seconds.
- Default cache limit: 10 GiB. Cache exhaustion fails preview work visibly; it never evicts originals. Automatic LRU eviction is not implemented.
- Cache usage is scanned once at startup and updated as files are generated/removed, rather than rescanning every preview on every job.
- Catalog lists use compact indexed summary fields; HEIC decoder tile layouts are not retained in per-asset catalog metadata.
- Video transcoding is explicit, size-capped, duration-checked, and limited to one hour per command.
- Other services can consume space concurrently. ENOSPC and interruption remain recoverable failures, not success acknowledgments.

Install FFmpeg/ffprobe 8+ with HEIF tile-grid support. HEIC previews reconstruct the primary tile grid; treating stream zero as a full image would silently produce a cropped tile. Preview output is streamed through an application-enforced 16-MiB limit rather than trusting FFmpeg's advisory file-size flag.

The documented i5-14500/32-GB server should have ample compute for the intended non-ML workload, but resource claims must be benchmarked on the actual deployment. Codec subprocesses can use substantial memory even with one worker. Consider a measured systemd `MemoryHigh`, `MemoryMax`, CPU quota, and I/O priority; do not rely on Rust alone as a resource limit.

## Private deployment checklist

Use [server-handoff.md](server-handoff.md) for the ordered web-first pilot,
source/web bundle, Linux build, versioned staging, activation/rollback guards,
parser sandbox acceptance, isolated indexed restore drill and monitoring.

- Build a Linux x86_64 binary and the web bundle; do not copy macOS binaries.
- Keep backend bound to loopback. Use the existing nginx for HTTPS.
- Configure private DNS/routing so only the desired VPN/LAN can reach it. Decide separately whether home LAN without VPN is allowed.
- Native clients enforce HTTPS and normal certificate validation; no trust-all bypass.
- Set nginx `client_max_body_size 8m` or slightly above the chunk limit, appropriate timeouts, and preferably `proxy_request_buffering off` for upload routes.
- Rate-limit login/bootstrap by client IP in nginx in addition to application concurrency limits.
- Exclude `/api/v1/media/` and `/api/v1/exports/file/` paths from access logs or redact ticket values. Never log Authorization headers.
- Apply `Referrer-Policy: no-referrer`, `X-Content-Type-Options: nosniff`, and a CSP appropriate to the bundled local web assets.
- OpenStreetMap backgrounds are enabled by default; Settings → General → Map provides a per-browser toggle. Tile images explicitly use `referrerpolicy="origin"` to comply with the provider's tile policy. Only the application origin is shared, not photo paths or ticket URLs; other requests retain `no-referrer`. Browser caching is left enabled. Tile failures remove the background layer and show an error with a Retry button while geographic markers remain usable.
- Use systemd `RequiresMountsFor=/mnt/Media/PhotoLibrary`, least-privilege writable paths, restart policy, and mount marker enforcement.
- Test expected mount loss, reboot, VPN changes, and other hosted apps before enabling real uploads.

No DNS, nginx, tunnel, firewall, server deployment, signing, or publication is performed by this repository's demo scripts.

## Retention

```sh
photos retention --execute
```

Managed Trash is now cleaned automatically after 30 days by a bounded server
worker, including startup catch-up. Indexed Trash is **manual-only** through
the owner-authorized web Trash action. See [library deletion](library-deletion.md)
for transfer, cancellation, recovery, and rollout eligibility review.

The offline command above processes a bounded batch of expired managed Trash
and managed renditions superseded more than thirty days ago. Repeat it for a
large backlog. Automatic Trash cleanup does not broaden that historical-version
policy to active photos. Shared paths remain while another nonexpired reference
needs them; catalog tombstones remain. Newer Trash is not touched.

Abandoned pending uploads are not automatically garbage-collected yet. Monitor their disk use and review them manually; never remove files belonging to active sessions blindly.

## Backup and tested restore

Stop the service for a consistent application snapshot:

```sh
photos backup /independent/destination/snapshot-2026-12-09 --include-originals
```

This uses a PostgreSQL `pg_dump` snapshot, a streaming portable catalog, a hash/size manifest, and verified original copies (`photos-postgres-v1`). Matching PostgreSQL client binaries must be on PATH or configured through `PHOTOS_PG_BIN`. The `COMPLETE` marker is written last. Without `--include-originals`, the result is metadata-only and **not a full backup**.

Routine `make update`/`make rollback` instead take **catalog-only checkpoints**
under `/var/lib/photos/deploy-snapshots/`: a native schema dump including recovery
journals, plus checksum/completion receipts. They never copy media or previews,
do not count as full-media backups, and do not change the explicit backup/restore
commands below. See [make-workflow.md](make-workflow.md).

Indexed libraries use `photos-postgres-v2`, adding complete tree inventories,
source-local Trash, sidecars and source/move/ingestion catalog rows. New snapshots
also checksum their portable catalog and native dump. A successful full snapshot
records a receipt for health monitoring; it is never automatically certified as
independent/off-site protection. Snapshot directories and completion markers are
flushed before that receipt is recorded.

Use a versioned independent destination with off-site coverage. Daily full-copy snapshots are simple but not space-efficient; integrate this snapshot protocol with your chosen deduplicating/encrypted backup system. Backup scheduling, encryption keys, off-site transport, and real backup freshness reporting require an explicit operational choice.

Restore to **empty** destinations with the service stopped:

```sh
photos --data /new/ext4/state --originals /new/media/library --cache /new/ext4/cache \
  restore /independent/destination/snapshot-2026-12-09 --execute
```

Configure a new empty PostgreSQL schema/database through `PHOTOS_DATABASE_URL` and `PHOTOS_DATABASE_SCHEMA` before restoring. The restore tool verifies backup bytes before writing, copies/re-verifies originals, rewrites original paths, clears stale preview references, requeues previews, and creates a storage marker. `scripts/restore.py` is retained only for legacy SQLite backups; do not use it for PostgreSQL snapshots. Keep the restored service private. Existing bearer tokens remain valid unless revoked; revoke them after a security incident.

The restore command is tested with disposable fixtures. Before trusting production data, restore a real snapshot onto separate storage, open representative photos/videos/Live Photos, and confirm family isolation and original downloads.
