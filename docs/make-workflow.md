# Make workflow

Run `make` for help. Run all targets as your normal user, **not `sudo make`**.
Server management targets request normal sudo authentication only for their
Photos-specific privileged steps. The existing initial-install instructions
remain in [server-deployment.md](server-deployment.md).

## Local development and publishing

```sh
make build
make test-tools
make test-integration
make publish MESSAGE="Describe the reviewed change"
```

- `build`: locked npm dependencies, web tests/build, Python tooling tests, Rust
  formatting, Rust library tests and a locked release build. Default Cargo
  concurrency is two jobs. It does not deploy, install system tools, sign
  anything or start PostgreSQL. These portable checks are **not** the full
  browser/PostgreSQL/device acceptance suite.
- `test-tools`: Python tests only, using disposable fixtures/mocks.
- `test-integration`: the existing project-local PostgreSQL test helper, using
  a new random test database; requires PostgreSQL/pgvector installed locally.
  Never point test helpers at your deployed application database.
- `publish`: requires `MESSAGE`, a named branch and configured remote upstream,
  and no pre-staged changes. Tests first, refuses changes introduced during the
  build, stages/commits only allowlisted changed source paths, then performs a
  normal (never force) push to that branch's upstream. Unknown files, personal
  media, local configs, dumps and signing material are refused rather than
  swept into `git add -A`. Existing staged work is not discarded.

Publishing happens **only when you explicitly run `make publish`**. The code
agent preparing these targets does not commit, push or publish automatically.

## Routine server commands

From your normal server clone, for example `~/repos/photos`:

```sh
make deploy-preview
make update
make status
make logs
make rollback
make recover
```

`deploy-preview` reads the installed release/schema/service/health without
pulling code, building, snapshotting, stopping or migrating anything. It is
not a diff against freshly fetched upstream code: remote tracking may be stale.
It needs sudo to inspect protected deployment state and credentials without
printing the credentials.

It also reports managed Trash already 30 days old, before any migration. Review
that count before deploying automatic retention; see
[library deletion](library-deletion.md). Existing eligible managed Trash will
be permanently cleaned when the updated server starts.

`status` shows actual/recorded release IDs, the last operation phase, the
Photos unit status and loopback readiness. `logs` prints the last 100 Photos
journal entries. Review logs before sharing; media paths and diagnostics may be
sensitive. Status/logs remain usable without a running database where possible.

## What `make update` does

1. Requires Linux, a normal user, a clean named-branch checkout and configured
   upstream. Acquires a checkout-wide management lock and pulls **fast-forward
   only**. Dirty/staged/untracked source work is preserved by refusing the update.
2. Uses the newly pulled management implementation. Builds in this checkout,
   reusing ignored `target/`, `web/node_modules/` and `web/dist/`. No Git worktree
   is created, on either success or failure.
3. Builds/tests with two Cargo jobs and lower scheduling priority, copies only
   allowlisted release files into ignored `build/photos-release/`, seals the
   Linux release, and verifies architecture/inventory. Requires the existing
   pinned Rust 1.100.1 toolchain, compatible Node/npm and Python 3.11+. No shared
   toolchain upgrades or package installs are performed automatically.
4. Verifies completed initial setup/admin bootstrap, current immutable release,
   root-owned service/site identity, no unit drop-ins, saved configuration,
   current schema, readiness, previous-release identity and no pending operation.
   An already-active identical release is a no-op.
5. Proceeds without a typed confirmation. The helper stops Photos only; it cannot
   pause unrelated apps or prove a private route on your behalf.
6. Acquires the cross-checkout Photos deployment lock. Stages/verifies the new
   release, stops **only `photos.service`**, and takes a catalog-only PostgreSQL
   checkpoint before any candidate schema migration. Neither app binary is
   opened to create it, so the first update from older code is supported.
7. Uses the existing snapshot/schema-guarded activator, then runs the candidate's
   offline `doctor`/migrations under the service's bounded profile.
8. Starts only Photos, checks backend readiness and, if enabled, configured
   verified HTTPS/private-access checks. Records `/opt/photos/previous`, the
   root-private lifecycle receipt and the local catalog checkpoint.
9. Retains exactly one checkout-local release package, not a package per attempt.
   On the next packaging attempt, verifies its receipt, hashes, paths and ownership
   before replacing it. Unexpected edits/files, symlinks or ownership refuse
   replacement and preserve the directory for review. Tracked sandbox wrapper
   modes are never changed; executable modes are set on packaged copies only.
   Source changes introduced during building refuse deployment rather than
   being discarded. This is the same in-checkout caching model as Home, with
   Photos' additional immutable packaging and database safeguards.

Privileged Python commands use `-B -I` so root imports do not leave root-owned
`__pycache__` files in the checkout.

### Worktrees left by the previous updater

After pulling this version, you can explicitly run as your normal user:

```sh
make clean-build-worktrees
```

This creates no worktrees. It removes only registered, detached `.photos-build-*`
siblings belonging to this repository, with unchanged source content/staging,
only known generated outputs and known wrapper mode changes, and user-owned
files. Unexpected files, source edits, foreign-owned files, or changes during
inspection retain the worktree. It holds the same checkout management lock as
updates/publishing. Unregistered directories and older `photos-deploy-*` layouts
are not removed; inspect those separately rather than using a wildcard delete.
No cleanup has run merely by installing this code or running `make update`.

Compilation runs as the normal user with limited concurrency/priority, not inside
the service's 2 GiB cgroup. Measure impact alongside your other apps. Maintenance
backup/doctor units use the Photos service's isolation/resource properties and
an explicit runtime limit; a timed-out launcher may leave a unit, so recovery
checks/stops only the journaled `photos-maint-*` task before restarting any code.

No nginx reload/rewrite, other service restart, tunnel/DNS change, PostgreSQL
role/cluster change, source adoption, cache purge or retention command is part
of a routine update. If the new coordinator's service/site templates differ
from installed files, it refuses for separate operator review rather than
silently rewriting shared configuration.

## Catalog checkpoint cost and independent protection

Local deployment checkpoints are retained below
`/var/lib/photos/deploy-snapshots/`. Each contains a native PostgreSQL schema dump
(including catalog, source references, embeddings and recovery journals), a
checksummed manifest and a completion marker. **No original, registered source
tree, sidecar, Trash file, thumbnail or preview is copied or traversed.** Required
space scales with the database, not the photo collection. Low space, an unreadable
dump, a live process lock or an incomplete checkpoint refuses activation/migration.
No old snapshots/checkpoints are automatically purged.

Default snapshot task budget is one hour; explicitly increase it if needed:

```sh
make update PHOTOS_BACKUP_TIMEOUT=7200
```

The allowed range is 60–86400 seconds. These same-disk checkpoints are database
activation safeguards, **not media backups or independent/off-site protection**.
They cannot recover missing/deleted originals. Explicit full-media backup and
isolated full restore commands are unchanged; retain your independent media
backup. Old full deployment snapshots remain untouched and are accepted for
interrupted-operation recovery. Checkpoints do not update full-backup freshness.

## Rollback and failure recovery

`make rollback` requires a previous **successful** active release, so it is not
available immediately after first installation. It proceeds without a typed confirmation,
verifies the previous binary's schema version equals the actual live schema,
takes a fresh catalog-only checkpoint, switches code and checks health. It never restores,
resets or rewinds the database/media. A successful rollback swaps current and
previous code references.

On an update failure, the helper attempts old-code recovery only after stopping
its own maintenance task/Photos, checking the process lock and querying the
actual schema. If it still matches the old binary, code-only recovery can
restart that release. Failed candidates/partial snapshots are retained.

**If the schema advanced or recovery is uncertain, old-code restart is refused.**
Verified Photos units are left stopped on incompatible-schema recovery. If
ownership or unit identity changed outside the operation, inspect actual status
rather than assuming the helper could safely stop that unit. Forward-fix or perform
deliberate recovery into **new empty destinations** under operator review. A native
catalog dump needs compatible PostgreSQL/extensions and still-existing original
paths; it must not be fed to the full-media restore command or blindly restored
over a live database. Never point an old binary
at the newer database to get around this guard.

After a crash/interruption:

```sh
make status
make logs
make recover
```

Recovery proceeds without a typed confirmation; stop external writers before running it. It uses
`/var/lib/photos/update-state.json`, not guesses based on a symlink. Pending
operations block another update. Incompatible schemas, altered state/templates,
live task/process locks or incomplete/stale required snapshots fail closed.
Do not delete receipts, force-switch symlinks, restore over live originals, or
pull another revision while investigating an incomplete operation.

Only the last operation/previous reference is recorded in lifecycle state;
retained release/snapshot directories remain available for explicit reviewed
maintenance. Only the single owned build-staging package is replaced automatically.
Deployed releases, snapshots and media are never automatically purged. Cargo's
reusable cache can still grow with dependencies/toolchains; this is not a
fixed disk-space quota. Disk capacity for builds and catalog checkpoints must still
be monitored.

Local fixture/mocked tests do not prove Ubuntu end-to-end update/rollback or
independent restore. First exercise these commands on the copied-library
deployment and confirm existing apps remain healthy.

The runtime environment/profile must match the reviewed bootstrap layout plus
explicit source-root approvals. Use [source-root approval](source-roots.md) for
`make source-preview ROOT=/path ACCESS=read-write`, `source-add`, and
`source-recover [FINISH=1]`. These preserve existing roots and update the Photos
service/maintenance profiles together; ordinary `make update` never widens
source approval to make a check pass. Other storage paths and optional inference
environment changes still require separate review.
