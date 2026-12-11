# First Photos application deployment (Ubuntu)

Target: **your passed-in hostname**. Preparation does not connect to or deploy
anything on the server. The database/demo bootstrap must already be complete.
The script is a **server-side** tool, not another Mac SSH launcher.

After completing initial deployment, use the [Make workflow](make-workflow.md)
for routine `make update`, `status`, `logs`, `rollback` and `recover`.
The first-install helper below is not reused as an upgrade command.

To add real media folders after updating the application, follow
[source-root approval](source-roots.md): `make source-preview`, `source-add` and
guarded `source-recover`. The initial demo-only layout remains supported.

All infrastructure uses permanent `photos` names from the start. Only the
sample source/library is called `demo`. There is no later promotion/rename step.
If you already completed the historical bootstrap under old names, run the
[one-time transition](server-layout-transition.md) **before installation**.

## Safety boundary

`scripts/deploy-server.py` prints a plan unless you select an action and
pass `--execute`. Every mutation requires its own typed confirmation. The
read-only `check` action needs sudo to inspect the protected Photos configuration.

Only Photos-specific resources are created:

- `/opt/photos/` — root-owned, verified, versioned Linux release and guarded
  `current` link. An existing prefix is refused, not adopted.
- `/var/lib/photos/deployment.json`, lock, local initial snapshot and
  runtime/cache/managed-storage initialization.
- `/etc/photos-bootstrap.env` — root-only first-account token.
- `/etc/systemd/system/photos.service` — service account `photos`, 2 GiB
  memory cap, CPUQuota 150%, lower CPU/I/O priority, fail-closed parser wrappers.
- `/etc/nginx/sites-available/photos.conf` — initially disabled.
- Later, only `/etc/nginx/sites-enabled/zz-photos.conf`.

**No package installs/upgrades, PostgreSQL server/role/cluster configuration changes, global nginx settings,
existing virtual hosts, tunnel edits, broad chowns, cleanup or real-media scans.**
Neither `/mnt/Media` nor the PostgreSQL `18/main` cluster is targeted.
`systemctl daemon-reload` refreshes unit metadata without restarting services.
The only shared-service operation is an explicitly requested, config-tested
**nginx reload**, never a restart.

The route matches the existing apps:

```text
verified private LAN/VPN route: photos.example.com (example only)
  -> existing nginx HTTPS listener 443 (HTTP 80 redirects to HTTPS)
  -> sites-available/photos.conf, server_name <your hostname>
  -> HTTP Photos 127.0.0.1:18088
```

There is **no extra nginx port**. The default socket selection is
`80`, `[::]:80`, `443 ssl`, `[::]:443 ssl`. Existing matching listeners
are required; the helper never creates a new protocol/socket or default host.
Rust alone gets a new loopback port.

Both virtual hosts reference your passed-in access include unchanged.
Its policy must allow exactly your passed-in CIDRs in order, followed by
`deny all;`. Broad default routes and loopback allowlists are rejected. The
probe address must belong to an allowed CIDR. IPv6 is denied unless you
explicitly allow an IPv6 network. Photos records the include's hash.
Its HTTPS host references your passed-in existing certificate/key paths;
files are not copied or modified.
Certificate hostname, expiry and system-trusted chain are checked.

Photos uses its own proxy settings (no unconditional WebSocket upgrade), 8 MiB
request limit for the app's chunked uploads, and suppressed request/error logs
to avoid capability-token leakage. Home's 1 KiB limit/CSP and Music's shared
proxy snippet are not copied. Forwarded protocol is `$scheme`; no real-IP
configuration is changed.

The helper **does not configure the tunnel or DNS**. Exclude Photos from every
public/wildcard tunnel route before activation, as the access include requires.
An allowed source IP alone is not proof of private ingress. Do not add a public
hostname route to make a failing private connection work.

Do not run concurrently with nginx/systemd/package administration. The script
checks occupied ports, hostname/zone/path/unit collisions and an effective-nginx
configuration hash and selected existing HTTP sockets, but it cannot lock out an unrelated administrator. A changed
baseline causes refusal, not restoration of somebody else's configuration.
First install also requires empty Photos state/originals and no existing `photos`
application schema (checked with a read-only query in the dedicated database).
It refuses rather than adopting a catalog or migrating another running setup.

## 1. Build the reviewed Git revision on Ubuntu

Use `~/repos/photos`. First commit/push the reviewed configuration changes on the development
machine, then synchronize the server checkout through your normal Git workflow.
Check `git status --short` before pulling; do not reset/clean local work or
previous build artifacts. No helper automatically commits or pushes.

If an earlier version was already built, use a fresh build worktree so a stale
`bin/photos` cannot be sealed with new source. From the synchronized checkout:

```sh
cd ~/repos/photos
git log -1 --oneline
BUILD="$HOME/repos/photos-deploy-$(git rev-parse --short=12 HEAD)"
git worktree add --detach "$BUILD" HEAD
cd "$BUILD"
npm ci --prefix web
nice -n 10 npm run build --prefix web
python3 scripts/release.py seal . --execute
python3 scripts/release.py verify .
CARGO_BUILD_JOBS=2 nice -n 10 bash scripts/build-linux.sh
python3 scripts/release.py verify . --linux
```

The worktree command refuses an existing destination. Preserve/review it rather
than overwriting it. Build as the normal user, **without sudo**.
Requires the pinned Rust **1.100.1** toolchain and existing build dependencies.
Use Node 22.12+ within 22.x, or Node 24+. Python must be 3.11+.
The build fetches locked Cargo dependencies, but installs no system packages.
Do not install/replace shared tooling automatically to resolve a missing
dependency. Compilation is limited to two jobs with lower priority, not a
guarantee of zero impact on other workloads.

## 2. Inspect and install (does not start the app)

No personal hostname, IP address, CIDR or certificate path is baked into the
tool. Pass all six settings using flags, or a private JSON file. The tracked
example uses reserved documentation-only addresses, which will not work as-is.

From the built release directory, create an **ignored local** configuration:

```sh
umask 077
cp -n deploy/server-config.example.json deploy/server-config.local.json
chmod 600 deploy/server-config.local.json
${EDITOR:-vi} deploy/server-config.local.json
```

Do not overwrite an existing local config. Replace every example with your
own hostname, server probe address, allowed networks and existing paths.
Do not put passwords or private-key contents in the JSON. Alternatively keep
this mode-600 file outside the checkout and pass its absolute path.

The equivalent individual arguments are:

```sh
--hostname photos.example.com --probe-address 192.0.2.10 \
--allow-cidr 192.0.2.0/24 --access-include /etc/nginx/photos-access.conf \
--tls-certificate /etc/letsencrypt/live/example.com/fullchain.pem \
--tls-key /etc/letsencrypt/live/example.com/privkey.pem
```

Repeat `--allow-cidr` for each reviewed network. IPv6 probe addresses are
supported and require the IPv6 HTTPS socket. Values are validated against
config/command injection. Do not mix `--config` with individual arguments.

```sh
python3 scripts/deploy-server.py
sudo python3 -I scripts/deploy-server.py inspect-nginx --config deploy/server-config.local.json
```

Inspection tests nginx, reads its effective configuration and validates the
passed-in access include/certificate. It prints HTTP/HTTPS sockets and a hash,
not the full config or credentials. It makes no file/service/database changes.
The IPv4+IPv6 HTTP/HTTPS sockets are defaults, but must already exist:

```sh
sudo python3 -I scripts/deploy-server.py check --release "$PWD" --config deploy/server-config.local.json
sudo python3 -I scripts/deploy-server.py install --release "$PWD" --config deploy/server-config.local.json --execute
```

Do not reuse the old HTTP-only `NGINX_LISTEN` shell array. To deliberately omit
IPv6, specify both `--nginx-listen 80 --nginx-listen 443`; the helper still
requires matching existing HTTP/TLS listeners. Complex listener options or
stream/mail configurations require manual review.

The `zz-photos.conf` enabled-link name sorts after the normal existing site
entries. Preflight must prove a current explicit default or a matching direct
listener in an earlier, already-included site. Otherwise it refuses rather
than silently changing an implicit default host. No other symlink is renamed.

The normalized settings are saved in root-private server state at
`/var/lib/photos/deployment.json`, outside Git. Later commands and
`install --resume` reuse them without needing the original JSON. If you pass
values again, they must match exactly; changes require operator review, not
silent reconfiguration. Preserve the deployment state.

Installation stages and re-verifies the release; runs actual FFmpeg/ffprobe
version, JPEG probe and decode smoke tests using transient Photos-only units
with the service's restrictions; initializes the empty managed-storage marker;
runs offline `doctor`/schema migrations in the isolated Photos database; takes
an initial full **local** snapshot; and uses the existing snapshot/schema-guarded
activator. Only then does it install the service and disabled nginx site.

The sandbox smoke test may fail under Ubuntu's AppArmor/user-namespace policy.
It never disables AppArmor, changes global namespace sysctls or falls back to
unsandboxed parsing. Review a narrow policy adjustment separately if needed.
These smoke tests do not establish complete HEIC/video fidelity, syscall/network
isolation acceptance, independent backups or production readiness.

The Photos-only profile explicitly sets `ProtectKernelTunables=false`:
systemd's locked host `/proc` submounts conflict with bwrap mounting a fresh
procfs in its PID namespace on Ubuntu. `ReadOnlyPaths=/sys` preserves sysfs
read-only protection without those `/proc` masks. This is a deliberate removal
of the outer proc/tunable mount restrictions, not an equivalent setting.
Photos still runs unprivileged with NoNewPrivileges, ProtectSystem=strict,
ProtectHome, PrivateDevices, ProtectKernelModules, ProtectControlGroups,
resource limits and mandatory bwrap namespaces/capability dropping. No global
sysctl, AppArmor policy or unrelated unit is adjusted.

The initial snapshot is under `/var/lib/photos/deploy-snapshots/`.
It is an activation safeguard on the same disk, **not independent protection**.
No fixture indexing occurs automatically.

### Recovering the pre-initialization bwrap failure

For an older release that was only staged and failed before `init-storage` or
`doctor`, do not edit/reseal `/opt/photos/releases/...`, delete deployment state,
or repeatedly resume the old build. The corrected coordinator needs a new
release identity so its later `start` commands verify the corrected service
profile, not the original profile.

After committing/pushing this fix, synchronize the normal server checkout
without discarding local work. Do not pull into an old sealed build worktree.
From the updated `~/repos/photos` checkout, first test the **full corrected
Photos profile** against the existing staged wrappers:

```sh
sudo python3 -I scripts/deploy-server.py sandbox-check --execute
```

This creates only temporary Photos tasks and runs both parser `-version`
commands with the exact shared service properties. It loads the saved private
settings automatically, never opens the app schema or writes previews/originals,
and does not replace a release/service/site. A failure saves a private diagnostic;
stop and review it rather than stripping additional protections.

If that passes, build a fresh revision using section 1's worktree/build commands.
From that **new** built worktree:

```sh
sudo python3 -I scripts/deploy-server.py replace-staged --release "$PWD" --execute
sudo python3 -I scripts/deploy-server.py install --release "$PWD" --resume --execute
```

Confirm `PHOTOS REPLACE-STAGED`, then `PHOTOS INSTALL` respectively.

Replacement requires the same setup identity/configuration/access hash/nginx
baseline, an unactivated schema-5 stage, no Photos unit or site/bootstrap files,
empty state/cache/originals/snapshot directories and no app schema. It verifies
the old immutable release, the new Linux release, and that the new release
contains this exact coordinator/release tool. It retests the full version-only
sandbox profile before changing the receipt, stages the new release and records
the previous ID in `staged_history`. The old release remains unchanged.
No migration, activation, app start or nginx reload occurs during replacement.

Any later-phase data, changed configuration, existing target release or partial
replacement is refused for operator review. An interrupted replacement has a
private intent receipt and cannot be blindly retried or bypassed with `--resume`.
This is **not** a general update/rollback command for deployed libraries.
After successful installation, continue with section 3 below.

## 3. Start locally; create the first administrator

Use the installed script for subsequent actions:

```sh
sudo python3 -I /opt/photos/current/scripts/deploy-server.py start --execute
```

The script starts **only** `photos.service`, checks readiness, then enables
that service at boot so it recovers after reboot, like the other apps. A failed
startup/readiness check does not newly enable it at boot.

From a separate Mac terminal, forward the private app port:

```sh
ssh -N -L 127.0.0.1:18088:127.0.0.1:18088 user@your-server
```

Open `http://127.0.0.1:18088`. Retrieve the first-account token on the server:

```sh
sudo cat /etc/photos-bootstrap.env
```

Use only its value in the bootstrap form. This is an intentional one-time
secret display: do not paste it into chat, commands, screenshots or reports.
The remote connection is protected by SSH; the browser connection is local.
After creating the administrator:

```sh
sudo python3 -I /opt/photos/current/scripts/deploy-server.py finish-bootstrap --execute
```

This verifies an administrator exists in the dedicated database, moves the token
out of the runtime filename (retaining a private `.disabled` file), and restarts
**only Photos** so the token leaves its process environment.

Once logged in, create a private demo library and use Sources to select
`/var/lib/photos/demo-media`: scan, review, then explicitly index it.
Only these copies are allowlisted; no real-library folder is enabled.

## 4. Enable the normal subdomain site, separately

After reviewing private ingress/HTTPS policy:

```sh
sudo python3 -I /opt/photos/current/scripts/deploy-server.py enable-proxy --confirm-private-ingress --execute
```

It refuses if nginx's baseline or selected listeners changed, an enabled link
already exists, or administrator bootstrap is unfinished. It adds only the new
link, runs `nginx -t`, gracefully reloads nginx, then checks readiness using the
passed-in hostname with normal TLS trust/SNI through your **probe address**, not loopback.
`curl --resolve` supplies the LAN address without changing DNS; proxies, curlrc,
redirect following and insecure TLS bypasses are disabled. The check requires
HTTP 301 to HTTPS, HTTPS readiness 200 from the permitted LAN, and HTTPS 403
from loopback (including IPv6 loopback if selected). It does not require
those nginx ports to be free—they are already serving other apps. If the config test fails, only the link it just created is
withdrawn; live nginx is not reloaded.

Shared tunnel routes remain untouched. Verify Photos is absent from public and
wildcard hostname routes before enabling it. The LAN checks do not prove private external access. Verify the new
hostname and every existing app after routing; verify unauthorized external
access is refused. Do not change the tunnel's catch-all or other hostname routes.

Photos was already enabled at boot after its successful `start` check. The
separate `enable-boot` action remains available for an explicit re-enable.

## Failures, diagnostics and narrow rollback

Failures do not trigger database resets, shared config restoration or broad
deletion. Command failures after confirmation save mode-600 root-owned
`deployment-error-*.txt` diagnostics under `/var/lib/photos/`; the exact
path is printed. Inspect locally before sharing: captured output may contain
sensitive details. Timeout/interruption may leave a command/unit running;
inspect it before retrying.

For a matching incomplete install only, rerun from the original build directory:

```sh
sudo python3 -I scripts/deploy-server.py install --release "$PWD" --execute --resume
```

Resume must use the same selected listeners (adjust the example above to your
original selection). It checks identities/content and does not repair unknown partial trees.
Crashes between journaling/creation, incomplete or stale (>24 hour) snapshots,
configuration/ownership changes, and a changed shared nginx baseline require
operator review. Do not delete deployment state to bypass guards. Completed
deployments cannot be upgraded through this first-install helper. Old deployments
using earlier hardcoded, extra-listener or HTTP-only designs are refused, not silently rewritten.

To withdraw only Photos:

```sh
sudo python3 -I /opt/photos/current/scripts/deploy-server.py disable-proxy --execute
sudo python3 -I /opt/photos/current/scripts/deploy-server.py stop --execute
```

`disable-proxy` requires the exact recorded link, tests nginx and reloads it.
If a reload/readiness check fails, inspect Photos-specific state and nginx
status; live routing may differ from disk configuration. No unrelated file is
restored automatically. `stop` retains all data, credentials, snapshots,
releases and PostgreSQL. Since `start` enables boot startup, separately review disabling
only `photos.service`. Tunnel-route removal is also a separate operation.

Before real-library adoption, complete the independent restore, codec/security,
resource and exFAT acceptance gates in [server-handoff.md](server-handoff.md).

This remains a first-install helper: fixed Photos service/database
names and paths, plus the completed database/demo bootstrap prerequisite. Making
connection values portable does not turn it into a general production installer.
Removing private values now does not remove them from existing Git history or
old ignored bundles/reports; review those separately before sharing.
