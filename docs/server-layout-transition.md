# One-time transition from historical bootstrap names

Use this only if you completed the old database/demo bootstrap and have **not**
installed or initialized the application. Running read-only nginx inspection
does not count as application deployment. New installations use
`scripts/setup-server.py` and stable names immediately.

The application infrastructure will be permanently named:

| Resource | Stable name |
| --- | --- |
| Service/account | `photos.service` / `photos` |
| Releases | `/opt/photos` |
| State/cache/originals/demo copies | `/var/lib/photos/{state,cache,originals,demo-media}` |
| Environment/bootstrap secret | `/etc/photos.env`, `/etc/photos-bootstrap.env` |
| nginx available/enabled site | `photos.conf`, `zz-photos.conf` |
| PostgreSQL cluster | `18/photos` |
| PostgreSQL role/database | `photos` / `photos` |
| Deployment command | `scripts/deploy-server.py` |

The database remains on **127.0.0.1:55432**. Other apps, PostgreSQL `18/main`,
nginx configuration, tunnel routes and `/mnt/Media` are not targeted.
No later rename is needed when replacing the demo library with real libraries.

## Before continuing the initial deployment

Commit/push the reviewed changes and synchronize the server checkout without
discarding local work. From `~/repos/photos`, identify the exact original remote
staging directory printed by the successful historical setup, or recorded in its
private local `.receipt.json`. Its `bundle.tar` contains the original fixture
manifest. No re-upload is needed if that archive remains on the server.
Do not guess a different manifest: it must match the completed root-owned setup
receipt and every demo file checksum.

```sh
cd ~/repos/photos
python3 scripts/migrate-pilot-layout.py
sudo python3 -I scripts/migrate-pilot-layout.py \
  --bundle /absolute/path/to/original/stage-directory/bundle.tar --check
```

The first command is a local plan. `--check` performs bounded database metadata
queries and hashes **only the approved demo tree**; it makes no persistent
changes and never scans the real media collection.

Checks refuse:

- Any occupied stable name, existing app service/alias or app deployment files.
- Missing/mismatched setup receipts, cluster markers or service-account identity.
- Any app schema, user tables, active database sessions or unexpected databases,
  role privileges/memberships, runtime files or modified/extra demo bytes.
- Symlinked/noncanonical runtime paths, non-ext4 storage, cross-filesystem moves,
  unexpected configuration, or a prior migration journal.

If the check passes:

```sh
sudo python3 -I scripts/migrate-pilot-layout.py \
  --bundle /absolute/path/to/original/stage-directory/bundle.tar --execute
```

Type `RENAME PHOTOS BOOTSTRAP`.

## What execution does

1. Repeats preflight and creates an exclusive, root-private journal at
   `/var/lib/photos-layout-migration.json`.
2. Saves private copies of environment/setup receipts, cluster config, native
   database dump and cluster role definitions under
   `/var/lib/photos-layout-backup-SETUP_ID/`. The dump must have a readable TOC;
   all backup hashes are journaled before mutation. Role/environment files
   contain sensitive credentials/verifiers: do not share them.
3. Renames only the marked database/role to `photos`, preserving SCRAM credentials
   and updating ownership comments. No database or role is dropped/recreated.
4. Uses Ubuntu's `pg_renamecluster 18 photos_pilot photos`. This stops/restarts
   **only that dedicated cluster** and updates its standard config/data/log
   paths. It does not administer `main`.
5. Renames the ext4 storage root in place, preserving media inodes/bytes and
   directory ownership, then writes `/etc/photos.env` with the same password,
   limits and new paths. The exact old environment is retained in the private
   safety copies before its runtime filename is removed.
6. Updates only the matching account's comment/home metadata (no home-copy or
   UID/GID/group changes) and bootstrap receipt. Verifies
   every demo checksum again, actual password login, UTF-8, pgvector, final
   cluster name/path/port/status and unchanged other-cluster metadata.

These local safety copies are **not independent/off-site backup protection**.
Stop external administration/writers during the transition. Port/session checks
and PostgreSQL rename locking fail closed, but no script can lock out another
administrator.

## Interruption or refusal

There is no automatic rollback, destructive cleanup or blind retry. The journal
records each completed phase. An interrupted transition may contain both old and
new names; **do not rerun setup, delete receipts/journals, or manually reset the
database to get past a check**. Inspect the exact journal step and private safety
copies for operator-led recovery. A completed journal intentionally prevents
running the transition again.

## After success

Continue [server-deployment.md](server-deployment.md) with a fresh build of this
revision. The passed-in hostname/IP/CIDRs/certificate configuration does not need
to change. Initial install/start now use `deploy-server.py` and `photos.service`.
Only the disposable source and library should be labelled **demo**.

The script has local fixture/mocked tests; actual Ubuntu `pg_renamecluster`,
systemd integration and filesystem durability still require the checked server
run. No server transition was performed by preparing these files.
