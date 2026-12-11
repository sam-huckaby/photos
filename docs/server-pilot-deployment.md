# First Photos application deployment (Ubuntu pilot only)

Target: **photos.huckaby.family**. Preparation does not connect to or deploy
anything on the server. The database/demo bootstrap must already be complete.
The script is a **server-side** tool, not another Mac SSH launcher.

## Safety boundary

`scripts/deploy-server-pilot.py` prints a plan unless you select an action and
pass `--execute`. Every mutation requires its own typed confirmation. The
read-only `check` action needs sudo to inspect the protected pilot configuration.

Only Photos-specific resources are created:

- `/opt/photos-pilot/` — root-owned, verified, versioned Linux release and guarded
  `current` link. An existing prefix is refused, not adopted.
- `/var/lib/photos-pilot/deployment.json`, lock, local initial snapshot and
  runtime/cache/managed-storage initialization.
- `/etc/photos-pilot-bootstrap.env` — root-only first-account token.
- `/etc/systemd/system/photos-pilot.service` — service account `photos`, 2 GiB
  memory cap, CPUQuota 150%, lower CPU/I/O priority, fail-closed parser wrappers.
- `/etc/nginx/sites-available/photos-pilot.conf` — initially disabled.
- Later, only its exact `sites-enabled` link.

**No package installs/upgrades, PostgreSQL server/role/cluster configuration changes, global nginx settings,
existing virtual hosts, tunnel edits, broad chowns, cleanup or real-media scans.**
Neither `/mnt/Media` nor the PostgreSQL `18/main` cluster is targeted.
`systemctl daemon-reload` refreshes unit metadata without restarting services.
The only shared-service operation is an explicitly requested, config-tested
**nginx reload**, never a restart.

The route matches the existing apps:

```text
private HTTPS tunnel: photos.huckaby.family
  -> existing nginx HTTP listener (same origin as the other apps)
  -> sites-available/photos-pilot.conf, server_name photos.huckaby.family
  -> HTTP Photos 127.0.0.1:18088
```

There is **no extra nginx port**. A read-only inspection lists existing simple
HTTP listen addresses; explicitly select the socket(s) used by the current
tunnel origin. The new virtual host reuses these, without `default_server` or
new socket options. Rust alone gets a new loopback port.
It **does not configure the tunnel**. Keep the existing nginx origin; if the
Photos hostname needs a route, add only that hostname using the existing
conventions and retaining its Host header. Confirm private Access/VPN policy
and HTTPS before exposure. No shared real-IP changes are
made; origin-side rate limiting sees the loopback peer and is shared across
pilot users. The site intentionally suppresses request/error logs to avoid
capability-token leakage.

Do not run concurrently with nginx/systemd/package administration. The script
checks occupied ports, hostname/zone/path/unit collisions and an effective-nginx
configuration hash and selected existing HTTP sockets, but it cannot lock out an unrelated administrator. A changed
baseline causes refusal, not restoration of somebody else's configuration.
First install also requires empty pilot state/originals and no existing `photos`
application schema (checked with a read-only query in the dedicated database).
It refuses rather than adopting a catalog or migrating another running setup.

## 1. Prepare and transfer a fresh source/web bundle

On the Mac, from `photos/`:

```sh
umask 077
python3 scripts/release.py package --output data/releases/photos-pilot-deployment-source.tar.gz
shasum -a 256 data/releases/photos-pilot-deployment-source.tar.gz
scp data/releases/photos-pilot-deployment-source.tar.gz huckaby@192.168.4.71:photos-pilot-deployment-source.tar.gz
```

The archive excludes personal media, credentials and host binaries. It is
**not a Linux binary**. Use a fresh filename if it already exists; neither the
packager nor the deployer overwrites releases. Do not overwrite a remote
filename you have not inspected. Normal SSH host-key verification applies.

On Ubuntu, create a fresh private operator-owned build directory, verify the
uploaded SHA-256 against the Mac value, inspect the archive, and extract there:

```sh
umask 077
sha256sum ~/photos-pilot-deployment-source.tar.gz
tar -tzf ~/photos-pilot-deployment-source.tar.gz
mkdir ~/photos-pilot-build
tar -xzf ~/photos-pilot-deployment-source.tar.gz -C ~/photos-pilot-build
```

`mkdir` must succeed without replacing anything. Enter the single `photos-...`
directory shown by the archive listing. Then build **without sudo**:

```sh
python3 scripts/release.py verify .
CARGO_BUILD_JOBS=2 nice -n 10 bash scripts/build-linux.sh
python3 scripts/release.py verify . --linux
```

Requires the pinned Rust **1.100.1** toolchain and existing build dependencies.
The build fetches locked Cargo dependencies, but installs no system packages.
Do not install/replace shared tooling automatically to resolve a missing
dependency. Compilation is limited to two jobs with lower priority, not a
guarantee of zero impact on other workloads.

## 2. Inspect and install (does not start the app)

From the built release directory:

```sh
python3 scripts/deploy-server-pilot.py
sudo python3 -I scripts/deploy-server-pilot.py inspect-nginx
```

Inspection tests nginx and reads its effective configuration, but prints only
candidate simple HTTP sockets and a configuration hash—not the full config or
credentials. It makes no file, service or database changes. Then select the
socket(s) used by the existing tunnel-to-nginx origin. For example, **only if
inspection reports these and they match that origin**:

```sh
sudo python3 -I scripts/deploy-server-pilot.py check --release "$PWD" --nginx-listen 80 --nginx-listen '[::]:80'
sudo python3 -I scripts/deploy-server-pilot.py install --release "$PWD" --nginx-listen 80 --nginx-listen '[::]:80' --execute
```

There is no guessed listener default. If nginx uses only IPv4, select only the
IPv4 socket; if it uses a specific IP/HTTP port, select that exact existing
socket instead. TLS-only, stream/mail or complex listener options require
manual review; the script will not invent certificates, add a plaintext port,
change protocols, or copy another site's `default_server`.
It also requires an existing explicit default host for each selected socket;
otherwise it stops for include-order review, so adding the new site cannot
silently replace an implicit default host. It never edits that existing default.
The selection is saved in the deployment state for later actions.

Installation stages and re-verifies the release; runs actual FFmpeg/ffprobe
version, JPEG probe and decode smoke tests using transient Photos-only units
with the service's restrictions; initializes the empty managed-storage marker;
runs offline `doctor`/schema migrations in the isolated pilot database; takes
an initial full **local** snapshot; and uses the existing snapshot/schema-guarded
activator. Only then does it install the service and disabled nginx site.

The sandbox smoke test may fail under Ubuntu's AppArmor/user-namespace policy.
It never disables AppArmor, changes global namespace sysctls or falls back to
unsandboxed parsing. Review a narrow policy adjustment separately if needed.
These smoke tests do not establish complete HEIC/video fidelity, syscall/network
isolation acceptance, independent backups or production readiness.

The initial snapshot is under `/var/lib/photos-pilot/deploy-snapshots/`.
It is an activation safeguard on the same disk, **not independent protection**.
No fixture indexing occurs automatically.

## 3. Start locally; create the first administrator

Use the installed script for subsequent actions:

```sh
sudo python3 -I /opt/photos-pilot/current/scripts/deploy-server-pilot.py start --execute
```

The script starts **only** `photos-pilot.service`, checks readiness, then enables
that service at boot so it recovers after reboot, like the other apps. A failed
startup/readiness check does not newly enable it at boot.

From a separate Mac terminal, forward the private app port:

```sh
ssh -N -L 18088:127.0.0.1:18088 huckaby@192.168.4.71
```

Open `http://127.0.0.1:18088`. Retrieve the first-account token on the server:

```sh
sudo cat /etc/photos-pilot-bootstrap.env
```

Use only its value in the bootstrap form. This is an intentional one-time
secret display: do not paste it into chat, commands, screenshots or reports.
The remote connection is protected by SSH; the browser connection is local.
After creating the administrator:

```sh
sudo python3 -I /opt/photos-pilot/current/scripts/deploy-server-pilot.py finish-bootstrap --execute
```

This verifies an administrator exists in the dedicated database, moves the token
out of the runtime filename (retaining a private `.disabled` file), and restarts
**only Photos** so the token leaves its process environment.

Once logged in, create a private pilot library and use Sources to select
`/var/lib/photos-pilot/demo-media`: scan, review, then explicitly index it.
Only these copies are allowlisted; no real-library folder is enabled.

## 4. Enable the normal subdomain site, separately

After reviewing private ingress/HTTPS policy:

```sh
sudo python3 -I /opt/photos-pilot/current/scripts/deploy-server-pilot.py enable-proxy --confirm-private-ingress --execute
```

It refuses if nginx's baseline or selected listeners changed, an enabled link
already exists, or administrator bootstrap is unfinished. It adds only the new
link, runs `nginx -t`, gracefully reloads nginx, then checks readiness using the
Photos Host header on the selected existing socket(s). It does not require
those nginx ports to be free—they are already serving other apps. If the config test fails, only the link it just created is
withdrawn; live nginx is not reloaded.

Keep the current tunnel-to-nginx origin unchanged. Any hostname-route addition
still needs **separate review and configuration**.
An origin-side HTTP check does not prove private external access. Verify the new
hostname and every existing app after routing; verify unauthorized external
access is refused. Do not change the tunnel's catch-all or other hostname routes.

Photos was already enabled at boot after its successful `start` check. The
separate `enable-boot` action remains available for an explicit re-enable.

## Failures, diagnostics and narrow rollback

Failures do not trigger database resets, shared config restoration or broad
deletion. Command failures after confirmation save mode-600 root-owned
`deployment-error-*.txt` diagnostics under `/var/lib/photos-pilot/`; the exact
path is printed. Inspect locally before sharing: captured output may contain
sensitive details. Timeout/interruption may leave a command/unit running;
inspect it before retrying.

For a matching incomplete install only, rerun from the original build directory:

```sh
sudo python3 -I scripts/deploy-server-pilot.py install --release "$PWD" --nginx-listen 80 --nginx-listen '[::]:80' --execute --resume
```

Resume must use the same selected listeners (adjust the example above to your
original selection). It checks identities/content and does not repair unknown partial trees.
Crashes between journaling/creation, incomplete or stale (>24 hour) snapshots,
configuration/ownership changes, and a changed shared nginx baseline require
operator review. Do not delete deployment state to bypass guards. Completed
deployments cannot be upgraded through this first-install helper. Old deployments
using the superseded extra-listener design are refused, not silently rewritten.

To withdraw only Photos:

```sh
sudo python3 -I /opt/photos-pilot/current/scripts/deploy-server-pilot.py disable-proxy --execute
sudo python3 -I /opt/photos-pilot/current/scripts/deploy-server-pilot.py stop --execute
```

`disable-proxy` requires the exact recorded link, tests nginx and reloads it.
If a reload/readiness check fails, inspect Photos-specific state and nginx
status; live routing may differ from disk configuration. No unrelated file is
restored automatically. `stop` retains all data, credentials, snapshots,
releases and PostgreSQL. Since `start` enables boot startup, separately review disabling
only `photos-pilot.service`. Tunnel-route removal is also a separate operation.

Before real-library adoption, complete the independent restore, codec/security,
resource and exFAT acceptance gates in [server-handoff.md](server-handoff.md).
