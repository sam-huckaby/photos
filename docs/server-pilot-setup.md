# Ubuntu demo + database bootstrap

Run this from the Mac, in the project directory. This prepares **only** the
private copied test library and PostgreSQL/pgvector. It does not deploy Photos.
Existing photos on `/mnt/Media` are neither read nor changed.

## Review, then execute

```sh
python3 scripts/setup-server-pilot.py user@server
python3 scripts/setup-server-pilot.py user@server --execute
```

An SSH alias works too; use `--port 2222` if needed. The default invocation is
**local plan only**: no connection, upload or server change. Execution requires
an interactive terminal and typing `SET UP PHOTOS PILOT`. Normal SSH host-key
verification/authentication and a separate sudo prompt remain enabled. Passwords
are never stored by the helper. The SSH user needs sudo permission for the
installer and permission to write its own private home staging directory.

Prerequisites: local Python 3.11+, server Ubuntu with `/usr/bin/python3` 3.11+,
sudo, `findmnt`, apt/dpkg, and configured repositories offering
`postgresql-18`, `postgresql-client-18`, `postgresql-18-pgvector`.
No repository is added. An apt refresh failure, missing candidate or simulated
upgrade/removal of an existing package stops setup; resolve it manually first.
Run without concurrent apt/package administration: the simulated dependency
plan is not an atomic lock covering the later installation.

## Changes made after confirmation

- Packages the 37 allowlisted local `demo-media/` copies into a private archive
  under ignored `data/server-pilot/`. Symlinks/unexpected files are refused.
- Uploads the archive to a new mode-700 directory under the SSH user's
  `~/.cache/photos-pilot-setup/`; checks archive and installer SHA-256.
- Requires canonical ext4 paths for `/var/lib/photos-pilot` and PostgreSQL
  storage, with a default **50 GiB reserve**, fixture headroom and a 3 GiB
  package/database allowance. `--reserve-gib` changes the reserve.
- Creates a dedicated `photos` system account with no login shell. An existing
  account is refused rather than adopted.
- Copies and hashes every fixture before exposing
  `/var/lib/photos-pilot/demo-media`, owned by `photos`. Never overwrites an
  existing final tree or a mismatched fixture.
- Refreshes configured apt indexes and installs the three version-matched
  PostgreSQL packages and new dependencies. Existing installed versions are
  retained. **Ubuntu package scripts may also create/start their standard
  default `18/main` cluster.** The helper does not stop, delete or reconfigure
  that cluster or other applications.
- Creates a separate `18/photos_pilot` cluster in
  `/var/lib/postgresql/18/photos_pilot`, auto-starting via Ubuntu's PostgreSQL
  service machinery. It binds only `127.0.0.1:55432`, uses SCRAM for TCP,
  128 MiB shared buffers and 20 connections. New clusters explicitly use UTF-8
  with the portable `C` locale; config strings are quoted and parsed before start.
- Creates a nonsuperuser `photos_pilot` login and owned `photos_pilot`
  database, installs `vector` into `public`, and checks cosine distance and
  actual TCP/password login. Occupied ports and unmarked cluster/role/database
  collisions are refused. Existing passwords are not reset.
- Saves generated credentials and future application paths in root-owned,
  mode-600 `/etc/photos-pilot.env`. The password is not printed, downloaded or
  passed in command arguments. Keep this file private.
- Creates empty private `state`, `cache`, `originals` directories below
  `/var/lib/photos-pilot`. These are not independent backups.

## Completion and interruptions

Success prints `PHOTOS_PILOT_RESULT` with noncredential checks/results and
other cluster statuses. A mode-600 local `.receipt.json` records the SSH exit
status; root-private server state is at
`/var/lib/photos-pilot/setup-state.json`. No terminal transcript is captured.

On interruption, inspect the reported error and saved state first. There is no
automatic rollback, cluster deletion or blanket cleanup. For a matching
incomplete setup only:

```sh
python3 scripts/setup-server-pilot.py user@server --execute --resume
```

Keep the same fixtures and reserve. Resume requires typing
`RESUME PHOTOS PILOT`, verifies copied files and ownership, and refuses foreign
resources. Interruptions during cluster creation, database creation/commenting,
or final file ownership/rename may require manual operator review rather than
automatic recovery. Completed setups cannot be reconfigured with this helper.

If an earlier installer stopped at the PostgreSQL config syntax error near
`.0`, the corrected installer can repair the marked cluster with the same
`--execute --resume` command; no cluster deletion is needed. Earlier versions
initialized SQL_ASCII templates: those control/template databases are left
intact, while the application database is explicitly created as UTF-8 from
`template0` and checked. An already-existing non-UTF8 application database is
refused, never automatically converted or deleted.

The private local bundle and exact remote staging directory are retained for
inspection/retry. After success, review and remove only those specific files
when no longer needed; they contain personal demo copies. Never publish them.

## Next deployment steps (not performed here)

Follow [server-handoff.md](server-handoff.md): build/stage the Linux application,
review dependencies and codec support, validate sandboxes under the service
account, initialize the managed-storage marker and application schema, and set
up independent backup/restore. Then configure the Photos systemd service,
nginx `sites-available` entry and private tunnel routing.

The new environment file uses `/var/lib/photos-pilot`, not necessarily the
paths in generic deployment examples; adapt and review those later. Its
allowlist contains **only** the demo tree, not `/mnt/Media`. The exFAT write-access
policy and real-library adoption remain separate decisions.

Local fixture/mocked tests do not establish real Ubuntu package, sudo, SSH,
PostgreSQL or storage acceptance.
