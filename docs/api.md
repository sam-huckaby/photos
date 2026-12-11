# API v1

Base: `/api/v1`. JSON except media and raw upload chunks. Authenticate with `Authorization: Bearer <token>`. Error bodies have an `error` string. Never put permanent tokens in URLs.

## Accounts and credentials

- `GET /health`: unauthenticated readiness/initialization state; no private inventory.
- `GET /ready`: minimal unauthenticated database/managed-mount readiness; returns
  200 `{"status":"ready"}` or 503 `{"status":"unavailable"}`, with no paths/counts.
- `GET /ops`: administrator account or dedicated `ops` monitor credential only.
  Reports storage/cache gates, unavailable source count, failed/stale jobs,
  incomplete-upload bytes and last full snapshot receipt. PostgreSQL volume
  capacity and independent/off-site protection are not inferred.
- `POST /auth/bootstrap`: `{email,password,name,bootstrap_token}`. Only before any account exists, and only when `PHOTOS_BOOTSTRAP_TOKEN` is configured.
- `POST /auth/login`: `{email,password,device_name?}`. Returns `{id,token,expires_at}`. Web sessions expire in seven days; named device credentials in ninety days.
- `POST /auth/logout`: revokes the current credential.
- `GET /me`, `GET /libraries`, `POST /libraries {name}`.
- `GET /libraries/{id}` returns account-only library configuration: `owner`, `configure_sources`, members, sources/availability, indexing jobs, and pending file operations. Only an owner/admin sees approved server roots.
- `PATCH /libraries/{id} {name}` renames an owned library. `POST /libraries/{id}/members {email}` adds an existing account as a contributor; `DELETE /libraries/{id}/members/{user}` removes one. The owner cannot be removed. Contributors have the library's browse/upload/organize/trash/restore rights, not membership or source administration. Membership is checked on each request, including media tickets.
- `POST /libraries/{id}/deletion {mode:"transfer",destination_id}` or
  `{mode:"transfer",new_library_name}` starts owner-only catalog transfer.
  `{mode:"delete"}` starts durable Trash-based deletion. Returns an operation ID;
  poll `GET /libraries/{id}` (`state`, `lifecycle.operation`, Trash counts,
  pending count and cleanup errors). `GET /libraries` includes lifecycle state
  and excludes removed libraries.
- `POST /libraries/{id}/deletion/cancel` starts operation-scoped restoration;
  previously trashed photos stay trashed and already-started permanent deletion
  cannot be undone.
- `POST /libraries/{id}/trash/empty-indexed` snapshots the currently trashed
  indexed assets for permanent deletion. Owner account only; never automatic.
  Managed Trash is automatically purged after 30 days. See
  [library-deletion.md](library-deletion.md) for authorization, backoff and recovery.
- `GET /users`, `POST /users {name,email,password}`: owner/admin account credentials only. New users get separate personal libraries. Administrators do not automatically gain access to others' photos.
- `GET /tokens`: own active credentials, never their secrets.
- `POST /tokens {name,library_id,album_id?,originals?}`: read-only integration token, expiring in one year. `originals` defaults false.
- `DELETE /tokens/{id}`: revoke one of your credentials, including a lost device.

Passwords require 12–256 bytes and are Argon2id-hashed. Bearer secrets are SHA-256-hashed in PostgreSQL. Native clients store secrets in Keychain/Android Keystore-backed storage. Re-enroll expired devices; automatic refresh tokens are not implemented.

Login attempts have persistent global (60/5 minutes) and normalized-account
(8/15 minutes) budgets in addition to a two-verification concurrency bound.
Successful logins clear that account's bucket; unknown accounts get the same
policy. Exceeding a budget returns 429. There is no forwarding-header trust or
public reset endpoint. Offline operator `reset-password` revokes all account
credentials; offline `monitor-token` issues expiring health-only credentials.

## Browsing and integration

```http
GET /assets?library_id=...&album_id=...&limit=60&cursor=...
GET /assets/random?album_id=...&media_type=photo&limit=20&exclude=id1,id2
```

Additional list filters: `q` (filename substring), `favorite=true`, `trash=true`, `media_type=photo|video|live` (comma-separated combinations are accepted). Use `media_type=photo,live` for a still-image slideshow. Limits are 1–200. List response:

```json
{
  "items": [{
    "id": "uuid", "library_id": "uuid", "name": "photo.heic",
    "media_type": "photo", "captured_at": "2026-12-01T12:00:00Z",
    "favorite": false, "version": 1, "deleted_at": null, "updated_at": 1796126400
  }],
  "next_cursor": null
}
```

Pass the opaque `next_cursor` back URL-encoded. Timeline order uses capture date, falling back to creation date, with ID as a tie-breaker. EXIF times without offsets remain local/unspecified rather than inventing UTC.

## Organization and geography

### Visual search and embedding indexing

- `GET /libraries/{id}/visual`: account-only member status, enable/pause gates,
  owner-management capability, eligible/indexed/pending/failed/waiting-preview
  counts, recent failures, resource budgets, free-space gate and worker cooldown.
- `POST /libraries/{id}/visual {action}`: library-owner account only;
  `enable|disable|pause|resume|index|retry`. Enable backfills existing previews;
  database triggers queue later current previews. Pause leaves queries available;
  disable retains derived data but gates processing/search. Retry clears the
  worker cooldown and retries failed jobs.
- `POST /visual/search {query,filter:{library_id,...},limit?}`: locally encode text
  and return up to 200 permission-filtered nearest photo matches (default 100).
  Response: `{items:[Asset + similarity],next_cursor:null,limit,model_key}`.
  Uses collection filters, library/album token scopes and default archive
  exclusion. Rejects Trash, filename `q`, and cursor; chronological sort does not
  control ranking. No pagination or filter-based visual bulk selection.
- Both server model configuration and explicit library opt-in are required;
  disabled/unconfigured returns 409, unavailable/busy/resource-limited worker
  returns 503. Jobs and vectors survive browser/server closure.
- Similarity is not a probability or a calibrated object-presence threshold.
  Photos without embeddings are absent; videos and Live Photos are not indexed.
  See [visual-search.md](visual-search.md) for setup, resource controls, backup
  semantics, actual-runtime testing and remaining limits.

### Background in-place indexing

- `POST /libraries/{id}/sources {path}` registers a canonical source directory. Requires an account credential, library ownership **and** administrator status. The path must be beneath `PHOTOS_INGEST_ROOTS`, with no overlap with another source, managed originals, state, or cache. Registration does not modify files.
- `POST /sources/{id}/scan` queues a persistent scan. Recursive discovery ignores symlinks and `.photos-trash`; non-photo/video files are recorded as skipped, not changed. Scans stop at **review** rather than importing automatically.
- `GET /ingests?library_id=...` lists the caller's accessible jobs and their `phase`, `state`, `files`, `bytes`, `indexed`, `skipped`, `failed`, and error. Account credentials only. `GET /libraries/{id}` includes the same progress and pending file operations.
- `POST /ingests/{id}/{action}` accepts `start` (review → indexing), `pause`, `resume` (including failed work), or `cancel`. Controls require administrator/owner authorization. Jobs persist in PostgreSQL and run without a connected browser. Startup requeues interrupted running jobs; already indexed paths are reconciled by checksum, not duplicated.
- New scans are explicit, not a continuous watcher. Missing mounts or changed directory identity stop work without deleting catalog entries. Changed previously indexed bytes fail visibly for review rather than silently replacing an asset/version.
- Assets now include `storage_type=managed|indexed` and `file_state=ready|moving`. Unfinished file moves are omitted from gallery/geo listings and block media access until recovered.
- Indexed `DELETE /assets/{id}` moves **all verified resources** to the source's `.photos-trash/<library>/<asset>/` directory using journaled no-overwrite, same-filesystem renames. Restore returns them to their original paths and refuses collisions. Indexed files and their previews are excluded from the thirty-day managed-retention cleanup. Manual clearing of trash removes the ability to restore those files.
- `POST /source-operations/{id}/retry` queues recovery of a failed file move, requiring account membership and delete/restore permission. Progress/errors are shown in Library settings. A failed multi-resource operation stays inaccessible until every resource is reconciled.
- Bulk Trash/Restore now return actual per-item `results`, `applied`, and `failed` counts; a filesystem failure may affect one asset without rolling back already completed assets. Clients must inspect `failed`, not only HTTP status.
- Indexed assets do not accept uploaded renditions, and upload deduplication never borrows indexed file paths. Automatic Live Photo/motion/sidecar pairing is not implemented for source scans; existing explicitly associated resource sets move together.

### Collection filters

- List filters also include `archived`, `include_archived`, `unassigned`, `from`, `to`, `min_rating`, `tag_id`, and `sort=newest|oldest|name`. Asset listings and random/slideshow requests exclude archived assets by default, including explicit album requests and album-scoped tokens. Set `include_archived=true` to include both archived and unarchived assets. `archived=true` selects only archived assets and takes precedence over `include_archived`. Apply the same flags to subsequent pages, timeline buckets, and filter-based bulk selections. The web Albums, Favorites, and Trash views explicitly opt in to preserve their browsing behavior.

  ```http
  GET /api/v1/assets?album_id=...
  GET /api/v1/assets/random?album_id=...&media_type=photo,live
  GET /api/v1/assets?album_id=...&include_archived=true
  ```

  Archiving does not remove album associations, change album membership counts, or revoke direct asset access. The geographic endpoints retain their independent viewport behavior and include archived assets. Integrations may retain previously downloaded images in their own caches; default archive filtering applies to new API listing results, not previously cached media or existing media tickets.
- `GET /timeline/buckets` applies the same authorization/filters and returns `{total,buckets:[{date,count}]}`.
- `date_basis=capture|deleted` chooses the date used by newest/oldest ordering, timeline buckets, and `from`/`to` filters. API default is `capture`; `deleted` requires `trash=true` and uses UTC deletion dates with an asset-ID tie-breaker for stable pagination. Pass the same basis on every page and filter-based selection. The web Trash view defaults to Deleted date and offers a Capture date toggle. Example: `GET /api/v1/assets?trash=true&include_archived=true&date_basis=deleted`.
- `POST /assets/bulk` takes `{selection,action,...}`. Selection is `{ids:[...]}` or `{filter:{...},exclude_ids:[...]}`. Actions: `favorite`, `archive` (optional `value`, default true), `trash`, `restore`, `add_to_album`, `remove_from_album` (`album_id`), `tag`, `untag` (`tag_id`). Explicit selections are limited to 20,000 IDs; filtered selections to 100,000 matches.
- `PATCH /albums/{id}` edits `name`, `description`, `sort_order`, or `cover_asset_id`. `DELETE` removes the album, not its media.
- `GET /tags?library_id=...`, `POST /tags {library_id,name}`.
- `POST /exports {selection}` builds a stored ZIP of verified current resources (1–2,000 assets, bounded by available cache space). Returns a one-hour download URL. Download rechecks the originating token and asset access.
- `GET /geo/clusters?library_id=...&west=...&east=...&south=...&north=...&zoom=...` returns authorized viewport clusters. West greater than east crosses the date line.
- `GET /geo/assets?library_id=...&west=...&east=...&south=...&north=...` lists all authorized geotagged assets inside the same viewport, independently of zoom and cluster truncation. Returns `{items,total,next_cursor,bounds}`. Use `limit` (default 50, max 200) and pass `next_cursor` as `cursor` for subsequent pages in the same bounds. Optional `album_id` narrows library access; token scope always applies. Results include archived assets but exclude trash, unlocated assets, and incomplete uploads. Stable ID ordering avoids duplicates between unchanged pages; changing the viewport starts a fresh listing.
- `GET /geo/nearby?library_id=...&latitude=...&longitude=...&radius_m=...` returns distance-ordered items and `next_cursor`. Pass its `distance_m` and `id` as `after_distance` and `after_id`. Optional `album_id` further narrows scope. Distances use a mean-Earth-radius sphere; no PostGIS is required.
- Metadata edits affect the catalog only. Clearing a location does not scrub embedded GPS from original downloads.

Assets also include nullable `width`, `height`, and `duration_seconds` once processing has extracted them.

- `GET /assets/{id}`: metadata.
- `GET /assets/{id}/thumbnail`: 480px JPEG.
- `GET /assets/{id}/preview`: 1600px JPEG, including video posters.
- `GET /assets/{id}/playback`: generated compatible video, or supported original container.
- `GET /assets/{id}/original`: primary original, requires `original` permission.
- `GET /assets/{id}/resources?version=...`: original-resource manifest, including hashes.
- `GET /resources/{id}`: one original resource; requires `original` permission.
- `GET /assets/{id}/versions`: retained rendition state and extracted metadata.

Media supports ETags, `If-None-Match`, and single byte ranges. Unsupported browser codecs can still be downloaded; `photos transcode <asset-id>` explicitly creates H.264/AAC playback media.

A display-only integration token can play generated derivatives, but cannot use direct original-video fallback without `original` permission.

For `<img>`/`<video>` clients unable to set headers:

```http
POST /media-tickets
{"asset_id":"uuid","kind":"thumbnail"}
```

Returns `{url,expires_at}`. Tickets last five minutes and retain the source credential's current permissions and revocation state. Kinds: `thumbnail`, `preview`, `playback`, `original`, or `resource:<resource-id>` for an individual retained resource (requiring original permission). They do not bypass private networking. Avoid logging ticket-bearing paths.

Trashed assets retain thumbnail/still-preview access for authorized users with `delete` (restore) permission until their cached previews are removed by retention. Read-only integrations cannot access Trash previews, including through tickets issued before deletion. Original/resource downloads and video playback require restoring the item first. Missing/unprocessed previews display a fallback; original bytes are never used as a Trash thumbnail fallback.

## Upload protocol

1. Reconcile device identifiers in batches of at most 500:

```http
POST /device-items/reconcile
{
  "library_id":"uuid","device_id":"stable-device-id",
  "items":[{"local_id":"platform-photo-id","fingerprint":"platform-change-marker"}]
}
```

Each result contains `local_id`, `state` (`new`, `pending`, `stored`, `changed`, `deleted`), and an existing `asset_id` when applicable. Device IDs are namespaced by the authenticated user. Treat `deleted` as a tombstone, not an invitation to re-upload.

2. Create an asset:

```http
POST /assets
{
  "library_id":"uuid","name":"IMG_1234.HEIC","media_type":"live",
  "captured_at":"2026-12-01T12:00:00Z",
  "device_id":"stable-device-id","local_id":"platform-id","fingerprint":"revision-1",
  "resources":[
    {"name":"IMG_1234.HEIC","role":"still","mime":"image/heic","size":12345,"sha256":"64 hex characters"},
    {"name":"IMG_1234.MOV","role":"motion","mime":"video/quicktime","size":54321,"sha256":"64 hex characters"}
  ]
}
```

Returns `{id,version,uploads:[{id,resource_id,name,size,offset,status?}]}`. Device/local/fingerprint must be supplied together for retry identity; omission is supported for standalone web uploads. Live Photos require both still and motion resources. Resource names in a rendition should be unique.

3. `GET /uploads/{id}` gives authoritative `offset`, `size`, `status`.
4. `PATCH /uploads/{id}` with raw bytes and `Upload-Offset`. Maximum chunk 8 MiB; clients use 4 MiB. Returns committed `{offset}`. On 409, query status before retrying.
5. `POST /uploads/{id}/complete` verifies the entire resource's SHA-256, then commits it. A hash failure resets offset to zero.
6. `POST /assets/{id}/finalize {version}` only succeeds when every required resource is verified. Returns `{status:"stored",independently_protected:false}`. Preview work is independent.

For a subsequent phone edit, `POST /assets/{id}/versions` with `{resources,device_id,local_id,fingerprint}`, then repeat steps 3–6. The previous version remains current until finalization. Finish a pending rendition before starting another.

Uploads are retryable across process restarts. Uploaded bytes are deduplicated only within a library; imported duplicate files are initially preserved deliberately.

## Organization and lifecycle

- `PATCH /assets/{id} {favorite?,name?}`.
- `DELETE /assets/{id}`: thirty-day trash, never a phone-delete instruction.
- `POST /assets/{id}/restore`: restore if retention has not expired.
- `GET /albums?library_id=...`.
- `POST /albums {library_id,name}`.
- `POST /albums/{id}/assets/{asset-id}`, `DELETE /albums/{id}/assets/{asset-id}`.
- `GET /changes?library_id=...&after=<sequence>`: up to 500 ordered changes; repeat with the last sequence. Album tokens see only permitted album assets.
- `GET /status`: authenticated storage, job, import state; no independent-backup claim.
- `POST /jobs/{id}/retry`: retry a failed preview job you can modify.

## Useful error codes

| Code | Meaning |
|---|---|
| 401 | Missing, revoked, or expired credential |
| 403/404 | Permission denied or inaccessible resource |
| 409 | Retry conflict, incomplete resource set, or deletion tombstone |
| 413 | Chunk exceeds body limit |
| 429 | Concurrent password-verification budget reached |
| 503 | Media storage unavailable or request concurrency budget exhausted |
| 507 | Free-space reserve reached; stop producing more temporary data |
