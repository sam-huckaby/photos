# Operational source-root approval

Use this after the initial Photos deployment. The demo root is retained; no
existing photos/library need deleting or relocating. Root approval changes only
Photos configuration. Registration, scanning and indexing still require explicit
actions in Library settings.

## Deploy this support first

Publish the reviewed changes, then from the normal server checkout as your normal
user:

```sh
make test-tools
make deploy-preview
make update
```

Do not run `sudo make` or manually edit `/etc/photos.env`. The default, demo-only
service/environment remain byte-compatible until a root is explicitly approved.
The source-management command verifies it matches the active sealed release;
pulling source code alone is not enough.

## Preview and approve a root

Substitute your actual canonical directory:

```sh
make source-preview ROOT=/mnt/Media/Family ACCESS=read-write
make source-add ROOT=/mnt/Media/Family ACCESS=read-write
make deploy-preview
make status
```

`source-preview` reads mount metadata (target, type and persistent UUID), checks
that the `photos` user can traverse/read the root and, for write-enabled roots,
has filesystem write permission. It creates no source records, write probe,
approval receipt or service changes. Normal management locking still applies.

`source-add`:

1. Requires a healthy, owned deployment with no pending update/configuration
   operation. Refuses symlinks, missing folders, system/application/database
   paths, overlapping/aliased roots and unreviewed filesystems. Supported source
   filesystem types are currently **ext4 and kernel exFAT**, with a discoverable
   UUID. Subdirectory bind-mount aliases require separate review; use the direct
   filesystem path. Root paths cannot contain whitespace or configuration metacharacters;
   filenames/subfolders within the root can.
2. Runs a bounded transient task as `photos` with the same service isolation,
   resource limits and candidate source permissions. A read-write approval
   creates only a uniquely named `.photos-root-check-*` fixture below the root,
   containing tiny generated binary files. It verifies file/directory flush,
   checksum preservation, no-overwrite rename, and rename-back/restore, then
   removes only its verified fixture. No existing image is opened or modified.
   A failed/interrupted fixture is retained for exact-path review, never
   recursively swept away.
3. Journals the exact old/new environment, unit, guard and root receipt. Stops
   only `photos.service`, checks the process lock, and installs the new config.
4. Reloads the systemd manager, starts only Photos, checks loopback and configured
   HTTPS health, then commits completion. No other application is restarted.

No fstab changes, mounting/unmounting, package installs, account/group edits,
recursive chmod/chown, nginx/tunnel changes, database migrations or automatic
media adoption happen here. If the access check fails, review existing mount
options and directory permissions rather than broadly opening the drive.
On exFAT, normal per-directory POSIX ownership/ACL changes generally cannot solve
mount-wide ownership policy; shared-mount changes need separate review.

Write permissions are limited to the explicitly approved directories, not the
entire media mount. The main service keeps `ProtectSystem=strict`, `ProtectHome`,
mandatory parser sandboxes, resource limits and its unprivileged account.
`RequiresMountsFor` covers the additional roots.

The root-owned startup mount guard is a small **check-only** `ExecStartPre=+`
command: it needs the host mount/device view to check target/type/UUID, before
the application's private-device/per-path bind namespace. This privilege prefix
applies only to that trusted metadata check, not the app or parsers. The actual
service also runs a second unprivileged, access-only pre-start check in its
actual filesystem namespace. The user/namespace write probe compares the host-verified device ID because systemd
bind mounts and `PrivateDevices` can hide/change UUID/target discovery.

For scan-only access use `ACCESS=read-only` (the default). It adds an explicit
read-only namespace path and performs no write probe. Indexed Trash/Restore is
intentionally blocked there. Upgrade explicitly later with `ACCESS=read-write`;
the upgrade is probed too. Automatic access downgrades/root removal are not
implemented.

## Existing roots, updates and backups

Approvals extend, not replace, the allowlist:

```ini
PHOTOS_INGEST_ROOTS=/var/lib/photos/demo-media:/mnt/Media/Family
```

The protected receipt `/var/lib/photos/source-roots.json` binds approvals to
the deployment identity and installed mount guard hash. Service rendering,
environment validation, update/rollback tasks and initial-deployment maintenance
use the same approved roots/permissions. Ordinary updates do not silently
approve paths or rewrite this configuration.

**Before indexing a large library, review storage:** previews/catalogs need space.
Routine updates take catalog-only PostgreSQL checkpoints; they do **not** copy
originals, registered source trees, sidecars, Trash or previews. Explicit full-media
backups remain separate and copy media only when deliberately requested. Existing
independent backups are not automatically certified or scheduled.

Read-only size/capacity checks, with your actual path:

```sh
du -sh -- /mnt/Media/Family
df -h -- /mnt/Media/Family /var/lib/photos
```

Leave room for catalogs, previews, database checkpoints and the configured reserve.
No snapshot/release retention cleanup was added by this feature.

## Small real-filesystem acceptance before the full library

The automatic fixture validates live filesystem operations, **not power-loss
durability or complete original fidelity**. Before using Trash on family originals:

1. Copy a small photo/video sample from your independent backup into a uniquely
   named disposable subfolder under the approved root. Do not move originals.
2. Create a temporary test library and register **only that copied subfolder**.
   Scan, review, index and check previews/downloaded original checksums.
3. Trash/restore the copied sample, restart Photos and repeat verification.
   Check for collisions/no-overwrite behavior using disposable files only.
4. Remove the test library through its normal indexed Trash/explicit-empty
   workflow so its source registration retires. A still-active subfolder source
   correctly prevents overlapping registration of the whole parent directory.
5. Create/select the real family library, add the real root, review the scan and
   explicitly start indexing. Scanning/indexing stays read-only; previews live in
   Photos' cache. Unknown sidecars are not automatically associated with photos.

The drive must remain mounted at the recorded path. A missing/replaced mount
refuses service startup/maintenance rather than treating an empty fallback
directory as the library. Registered-source inode/device recovery after a
legitimate remount still uses the existing offline checksum-verified
`rebind-source` procedure; UUID approval does not bypass source identity checks.

## Interrupted configuration

```sh
make status
make logs
make source-recover
```

The default recovery stops only its recorded `photos-roots-*` task and Photos,
and restores the exact old configuration only if all files are recognized and
all currently registered sources remain covered. It never restores/deletes
catalog or media data. An interruption before configuration changes does not
restart Photos unnecessarily.

If a source was registered against the newly approved root before a later health
failure, reverting that approval would strand it. Recovery therefore refuses
rollback and leaves Photos stopped. After reviewing/fixing the mount/health
issue, explicitly finish the complete new configuration instead:

```sh
make source-recover FINISH=1
```

Finish accepts only an entirely installed, unchanged new configuration and
rechecks access/health. Unexpected operator edits are preserved, not discarded.
The pending flag prevents starting with a partially installed new configuration;
normal deployment operations refuse a pending source journal.

`/var/lib/photos/source-roots-operation.json` is root-private and includes
environment credentials for exact recovery. **Do not share its raw contents or
delete receipts/flags to bypass a refusal.** Recover before pulling another
coordinator revision. No system-wide garbage cleanup is provided.

Local tests cover mocked Ubuntu control flow and disposable filesystem probes.
The full-profile command must still be exercised on the actual Ubuntu filesystem;
no server approval or real-folder indexing occurs merely by building this code.
