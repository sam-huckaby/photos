# Private web-first pilot: server handoff

**No server has been changed by the local preparation work.** Mobile apps,
publication, real-collection adoption and destructive cleanup are out of scope.
Start with a copied, disposable pilot library, not your only originals.

For the inventoried Ubuntu host, [server-setup.md](server-setup.md)
provides the explicitly confirmed Mac-to-server demo copy and isolated
PostgreSQL/pgvector bootstrap. It does not deploy the application or configure
nginx, tunnel routing or the Photos service.

After bootstrap, [server-deployment.md](server-deployment.md) describes
the separately confirmed first-install application helper for
an explicitly configured hostname, the Rust app's loopback port, a normal nginx virtual host
on the reviewed existing HTTP/HTTPS sockets, passed-in certificate and private
access include (neither modified), disabled-by-default nginx site,
administrator bootstrap and narrow withdrawal. It does not edit tunnel routes
or shared nginx configuration.

## Prepared here

- Managed and indexed full snapshots, including sidecars, empty directories,
  source-local Trash and completed move journals. Isolated restore with explicit
  root remapping, checksums and original-source preservation.
- Persistent login throttling; offline password recovery/token revocation.
- Minimal `/api/v1/ready`, administrator-only `/api/v1/ops`, offline `doctor`,
  and a read-only monitor with snapshot-age checks.
- Allowlisted source/web release bundle tooling, a pinned-toolchain Linux build
  entry point, verified versioned staging and schema-aware activation guards.
- nginx/systemd examples and fail-closed Linux media/inference sandbox wrappers.

Local tests are not Linux/exFAT/certificate/VPN acceptance. Review `validation.md`
for actual executed checks and `acceptance.md` for the remaining limits.

## 1. Inventory and choose the pilot layout

From this Mac, the one-shot Ubuntu-aware collector prompts for an SSH destination
and uses normal SSH keys/password/MFA and host-key verification:

```sh
python3 scripts/server-inventory.py
# Or use an existing SSH alias / explicit account:
python3 scripts/server-inventory.py sam@SERVER
```

No script is installed on the server: probes stream over SSH stdin. It does not
use sudo, install packages, query databases, inspect media contents or scan the
collection. Reports are mode 600 in ignored `data/server-inventory/`; review
before sharing because IPs, paths, users and workload names remain sensitive.
Missing/denied probes are reported, not bypassed. `--dry-run` shows the SSH
invocation without connecting; `--print-collector` shows the remote commands.
Use `--port PORT` if needed. Namespace settings and pgvector files are inventory,
not proof of functioning isolation or a database-enabled extension.

On the server, record OS/architecture, current mounts, filesystem types, free
space and existing services without changing them. Remeasure; old capacity
figures from the development discussion are not current.

Choose:

- A dedicated PostgreSQL database and role; do not reuse another app's schema.
- Private hostname/certificate and whether access is VPN-only or VPN plus LAN.
- Managed originals directory, cache budget and free-space reserve.
- A small copied source tree under a separate approved root.
- A genuinely independent, versioned backup destination, restore-test space,
  off-site transport/encryption, and who receives alerts.

Example pilot paths (create deliberately; never substitute existing collection
roots blindly):

```text
/opt/photos/releases/              root-owned immutable application releases
/opt/photos/current                selected release symlink
/opt/photos/visual-venv/            optional isolated Linux CPU runtime
/opt/photos/models/clip-b32/        optional verified model, outside releases
/var/lib/photos/                   private state/process lock
/var/cache/photos/                 regenerable previews
/mnt/Media/PhotosPilotManaged/     managed pilot originals
/mnt/Media/PhotosPilotSource/      copied source fixtures only
<independent backup mount>/photos/ versioned full snapshots
<separate empty restore roots>/   recovery exercise
```

## 2. Install and verify prerequisites

Use the server's appropriate repositories/build process; no installation
command here assumes a particular distro repository is enabled.

- Linux x86_64 for the intended server; Rust **1.100.1** for the supplied build.
- PostgreSQL **18**, matching `pg_dump`/`psql`, and pgvector installed in `public`.
  A database administrator installs the extension before the restricted app role
  runs migrations. Do not grant the application superuser rights.
- FFmpeg/ffprobe **8+**, verified with representative complete HEIC grids.
  Inspect `ffmpeg -buildconf` and licenses; no media tools are bundled.
- `/usr/bin/python3` (3.11+), `/usr/bin/bwrap`, working unprivileged user namespaces.
  The wrapper expects `/usr/bin/ffmpeg` and `/usr/bin/ffprobe`; adapt and retest
  if the actual codec build is elsewhere.
- nginx, systemd, a dedicated `photos` user, and least-privilege read/write access.

Existing PostgreSQL instances/services must be preserved. Use a separate database
and appropriate SCRAM authentication. Keep its URL in `/etc/photos.env`, mode 600
and root-owned, never in argv, shell history, screenshots or checked-in files.
The examples are templates, not ready-to-apply production configuration.

## 3. Transfer/build/stage the application

On the Mac, `python3 scripts/release.py package --output data/releases/photos-source.tar.gz`
creates a private allowlisted Rust-source/prebuilt-web bundle. It excludes
personal media, databases, credentials, host binaries, models and unrelated
projects. Record its SHA-256 via a trusted channel. Do not publish it.

On the server, inspect/extract into a fresh operator-owned directory, then:

```sh
python3 scripts/release.py verify .
bash scripts/build-linux.sh
python3 scripts/release.py verify . --linux
sudo python3 scripts/release.py stage . --prefix /opt/photos --execute
```

The Linux build uses locked Rust dependencies and seals a new inventory including
the ELF binary. It does not install system packages, download a model, start a
service or run migrations. Toolchain/dependency versions are pinned; this is not
a claim of bit-for-bit reproducible Linux builds.

## 4. Configure privately before starting anything

Review/copy the env, systemd and nginx examples manually.

- Backend binds loopback only; firewall/DNS/nginx must enforce chosen VPN/LAN
  access. An nginx virtual host alone is not VPN enforcement.
- Set absolute state/original/cache paths, reserve and cache budgets.
- Approve only the pilot source with `PHOTOS_INGEST_ROOTS`, not all `/mnt/Media`.
- Set mount dependencies for every selected source. Give write permission only
  where explicitly testing indexed Trash/Restore.
- Install/verify executable sandbox wrappers. The example service puts them first
  in PATH; a missing/failing bubblewrap does **not** fall back to host parsing.
- Configure HTTPS and normal certificate validation, login IP throttling, request
  limits/timeouts, and log redaction. Capability URLs/Authorization must not leak
  into nginx logs.
- Keep visual configuration unset for the first media/parser smoke test.
- A strong random bootstrap token is used only for first-account creation, then
  removed from the service environment.

The service's 2 GiB total memory cap includes Rust, codecs and optional CLIP.
Do not assume it accommodates concurrent processing; measure before enabling
inference. CPU quotas and I/O priority also affect other hosted workloads.

## 5. Initialize, snapshot, activate, then start the pilot

Run offline commands with the same protected environment as the service and as
the dedicated service account. Use systemd's `EnvironmentFile` for a manually
reviewed transient unit if necessary; do not paste a password-bearing database
URL into a command line.

`photos` below abbreviates the full installed binary path
`/opt/photos/current/bin/photos`, or the newly built `bin/photos` before first
activation. `doctor` opens/migrates the configured schema and is offline-only.

1. Deliberately create and permission the empty pilot directories.
2. Use the newly built binary's `init-storage` on the verified managed mount.
3. Run `doctor` offline. This opens/migrates the dedicated schema and reports
   storage/job health; it is a report, not proof of independent backup.
4. Take a first full snapshot with `backup DESTINATION --include-originals`.
5. Stop the service if running. Activate the staged release:

```sh
sudo systemd-run --wait --pipe \
  --property=EnvironmentFile=/etc/photos.env \
  /usr/bin/python3 /opt/photos/releases/RELEASE_ID/scripts/release.py \
  activate RELEASE_ID \
  --prefix /opt/photos --state /var/lib/photos \
  --backup /absolute/path/to/fresh/full-snapshot --execute
```

Replace both `RELEASE_ID` placeholders with the full `photos-...` ID. The
transient unit loads only the reviewed protected service configuration; do not
substitute a broad unreviewed `sudo -E` environment.

Activation requires the state process lock, a matching Linux architecture, a
fresh catalog-only checkpoint (or legacy full snapshot) of the current schema
and intact metadata checksums. Routine Make updates create no media copies; the
manual full-backup example above is a separate explicit operation. Activation only
switches a symlink: it never runs migrations or starts/stops services. It refuses
an older binary when the database schema is newer.

6. Inspect/test nginx and systemd configuration, then start the private service.
7. Create the first account through HTTPS, remove the bootstrap token, and confirm
   unauthenticated/other-library access is refused.

## 6. Verify codecs, sandbox, inference and limits with copies

- Import/upload a small copied sample: JPEG, HEIC grids, varied video codecs,
  orientation/timezone/location cases. Verify full frames, timestamps, audio and
  original-download hashes.
- Exercise recursive source scan → review → index, browser closure, job errors,
  pause/resume and service restart.
- Test parser wrapper denial: unapproved paths and outputs outside cache must
  fail; verify child network/proc/filesystem isolation with Linux inspection.
  User-namespace/AppArmor policy may need a narrow, reviewed adjustment.
- Verify missing mounts do not create replacement storage folders.
- Force a bounded low-space/cache-limit case on disposable storage.
- Restart/reboot while processing; check recovery without original corruption.

For optional visual search, install the **CPU-only** PyTorch wheel separately
from the official CPU index, not the default CUDA-heavy Linux distribution:

```sh
python3.13 -m venv /opt/photos/visual-venv
/opt/photos/visual-venv/bin/python -m pip install \
  'torch==2.9.1+cpu' --index-url https://download.pytorch.org/whl/cpu
/opt/photos/visual-venv/bin/python -m pip install \
  -r /opt/photos/current/scripts/visual-worker-requirements.txt
```

Python 3.13/wheel availability must be verified on the actual distro. Transfer a
separately reviewed, verified model artifact deliberately; model weights are not
in the release bundle. Review/copy `deploy/visual-sandbox.json.example` to
root-owned, readable `/etc/photos-visual-sandbox.json` (non-secret paths only),
with the actual isolated Python runtime and canonical preview-cache directory.
Set `PHOTOS_VISUAL_PYTHON=/opt/photos/current/deploy/visual-sandbox-python`.
This uses a separate no-network/PID namespace with only runtime/model/read-only
cache mounts; it does not share the media parser's writable output mount.
Test inference, failure/cooldown handling and namespace isolation on Linux.
Set the other visual paths, restart, then use the confirmation
modal to enable **only the pilot library**.

Measure service-cgroup peak RSS, CPU, I/O, indexing/search throughput and cache/
database growth alongside your existing apps. Include concurrent HEIC/video and
CLIP work and a larger representative library. Mac timings are not capacity
results for this server. Exact cosine search currently has no ANN index.

## 7. Prove backup and restore before real adoption

Stop Photos **and every external source writer** for a coherent full copy.
Recover pending/failed source moves before backing up.

```sh
photos backup /independent/destination/UNIQUE-SNAPSHOT --include-originals
```

This reads/copies entire registered source trees, not just catalogued files.
Budget space/time accordingly, including Trash, unknown sidecars and empty
directories. The tool preflights a conservative original/source plus database/
metadata space estimate, then rechecks capacity per file. Other processes can
still consume space concurrently; this is not a filesystem quota.
Symlinks/special files, changed sources, unfinished moves and
overlapping destinations fail rather than silently omitting data. A completion
marker is written/synced last; failed/incomplete directories are not backups.
No cleanup of old snapshots is automatic.

For a restore drill, use a new empty database/schema, new empty managed storage
and new empty approved source folders. Explicitly map **every** source ID shown
in `manifest.json`:

```sh
photos restore /independent/destination/UNIQUE-SNAPSHOT \
  --source-root SOURCE_ID=/new/empty/approved/source \
  --execute
```

Repeat `--source-root` for multiple sources. Never restore over a live library.
The old source trees remain untouched. Visual indexing is disabled, previews are
rebuilt, unfinished source ingestion is paused and incomplete uploads restart at
offset zero. Complete byte sets and relative paths are preserved; filesystem
ownership, permissions, xattrs, symlinks, hardlink topology and modification times
are not a portable filesystem image. Reapply host permissions deliberately.
If a restore is interrupted, keep it offline and retry into fresh empty
destinations; there is no automatic filesystem rollback.

Open photos/videos, verify hashes and separate-user permissions, then exercise
Trash/Restore and rescanning against restored roots. Test actual exFAT flush,
rename, interruption and mount-loss behavior with disposable copies before
allowing moves in the real collection.

Choose backup scheduling/off-site encryption and keep keys recoverable outside
the host. A successful snapshot receipt is not proof of independent/off-site
protection; the API intentionally continues reporting that as unverified.

## 8. Monitoring, maintenance and rollback

- Poll `/api/v1/ready` without a token for minimal DB/mount readiness.
- Offline, use `photos monitor-token ADMIN_EMAIL --days 30` to issue a dedicated
  operations-only token (1–90 days). Its JSON output contains the one-time secret;
  use `umask 077` and extract `.token` into a protected file, never shell argv.
  This token can read operational health, not photos or account controls.
  Use that protected file for `health_check.py`.
  It does not follow redirects with credentials or weaken TLS verification.
  Tokens expire; arrange monitored renewal, not silent failure.

```sh
python3 /opt/photos/current/scripts/health_check.py \
  --url https://PRIVATE-PHOTOS-HOST \
  --token-file /protected/operator-token \
  --max-backup-age-hours 36
```

- Alert on nonzero exit, failed/stale jobs, unavailable sources, low disk/cache,
  and stale full snapshots. Also monitor the PostgreSQL volume independently;
  application filesystem free space is not the database volume's free space.
- Pending upload bytes are reported, but safe abandoned-upload cleanup and cache
  eviction are not automated. Review/monitor them.
- Managed retention remains explicit offline `photos retention --execute`.
  Decide policy/backups first; no destructive timer has been installed.
- Keep the prior release and its matching full snapshot. Same-schema rollback
  may select a verified older release after stopping the service. Never run an
  old binary against a newer schema: restore the matching snapshot into empty
  destinations first, or forward-fix. Never overwrite the current collection
  with an old database while leaving its newer files in place.
- Lost password: stop the service, use `photos reset-password EMAIL` with a
  protected stdin password (not argv); all that account's credentials are revoked.
  Restart and re-enroll integrations. No public reset endpoint exists.
- A legitimate remount may change a source's device/inode identity. Keep Photos
  and external writers stopped, verify the physical mount, then run
  `photos rebind-source SOURCE_ID` for a full-resource checksum dry run.
  `--execute` updates identity only after every verified original/Trash resource
  matches; the registered path is unchanged. It refuses empty catalogues,
  mismatched bytes and unfinished moves. Combined mount/unfinished-move failures
  require operator recovery review; never force-edit identity to bypass guards.

## Go/no-go for real collection adoption

Proceed only after real independent restore, Linux codec/sandbox/resource,
exFAT/mount/restart, HTTPS/VPN isolation and authorization checks pass, and exact
dependency/model notices have been reviewed. Preserve existing backups and adopt
one library/source at a time. Mobile apps can remain deferred.
