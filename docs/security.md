# Security and ownership

## Trust boundaries

This is a private-network family service, not a hardened public photo hosting platform. VPN access does not replace authentication.

- Every catalog/media operation checks user library membership.
- Album-restricted credentials cannot create broader credentials, read unrelated assets, or obtain originals without permission.
- Media tickets recheck the source credential and membership on each request.
- UUID storage paths are generated server-side; client filenames never select filesystem paths.
- Upload checksums verify transfer integrity, not whether a file is benign.
- Preview parsers run in subprocesses with time/thread/output/dimension limits. Strong OS sandboxing of those subprocesses is still an acceptance/hardening item.
- Browser source configuration requires administrator/owner authorization and startup-approved roots. Legacy copying/adoption CLI commands require operator filesystem access.
- The web stores its session token in sessionStorage, not a URL. Avoid untrusted scripts and extensions. The production bundle has no remote font/CDN requirement.
- Native credentials use device-only secure storage, but pending media exports are local private app data and should be considered sensitive.
- Device/server changes require explicit ledger handling to avoid mixing users' upload identities.

## Before public distribution

Private-pilot additions: login verification has a persistent 60-attempt/5-minute
global budget and an 8-attempt/15-minute normalized-account budget (successful
logins clear the account bucket). Unknown accounts use the same policy; buckets
survive process restarts and expire automatically. These limits can temporarily
deny legitimate access during an attack and do not replace nginx real-client-IP
limits. `photos reset-password EMAIL` reads a bounded password from stdin while
offline and revokes all that account's tokens; there is no unauthenticated
password-reset endpoint.

The Linux service example uses fail-closed bubblewrap FFmpeg/ffprobe wrappers:
no network, fresh PID/proc namespace, cleared environment, a single read-only
input file and an optional per-asset cache-output directory. No state directory,
database socket, model credentials or `/etc/photos.env` is bound. This is
defense-in-depth, not a claim of a proven parser sandbox: user-namespace policy,
codec behavior and combined workloads still require Linux testing. The CLIP
worker is not inside this parser wrapper; it retains its offline/no-inherited-
credentials process design and service-wide OS limits. Do not claim OS network
isolation for CLIP when using the direct Python executable.

The outer Photos systemd profile intentionally uses
`ProtectKernelTunables=false`: its locked host `/proc` masks prevented bwrap's
fresh procfs mount in the operator's Ubuntu A/B test. `ReadOnlyPaths=/sys`
retains read-only sysfs; the outer `/proc` tunable mount restrictions are not
retained. The service still runs as the nonprivileged `photos` account with
NoNewPrivileges and the remaining filesystem/device/module/cgroup/resource
controls. Parser namespaces/capability dropping remain mandatory; no global
AppArmor/sysctl relaxation or host-parser fallback is installed.

An optional separate `visual-sandbox-python` launcher is also supplied for Linux.
It clears the environment, unshares network/PID namespaces, and mounts only the
Python virtual environment, model and read-only preview cache (plus runtime
libraries/basic user identity files). It does not mount originals, indexed
sources, application state, the database socket or credential files. Configure
the root-owned `/etc/photos-visual-sandbox.json` explicitly and validate it on
Linux; Mac tests cover command construction, not kernel-enforced isolation.

Implement and review password changes/recovery, account lifecycle, stronger sustained login throttling, malicious-media fuzzing/sandboxing, token/device renewal UX, privacy disclosures, and independent security review. None of these should be replaced by “it is on a VPN.”

## Source ownership and dependencies

The application is independently authored; no Immich source, branding, assets, or client code is incorporated. No public source license has been selected. Do not assume a license grant for this repository's original code.

Third-party dependencies retain their own licenses. See `docs/dependencies.json` after running `python3 scripts/licenses.py`.

Most selected application libraries use permissive licenses (MIT, Apache-2.0, BSD, ISC, etc.). This is an inventory, not legal clearance. Review exact versions and notices before distributing binaries.

The Gradle wrapper is third-party Gradle software under Apache-2.0; its script headers and jar notices are retained. AndroidX and Kotlin dependencies require their corresponding notices when distributed.

FFmpeg/ffprobe are external prerequisites, not bundled binaries. Their build configuration matters: common FFmpeg distributions enable GPL components, and this app's optional H.264 transcode uses libx264. Invoking an external executable does not make its license disappear. Do not bundle or distribute media tools without auditing their exact build, required notices/source obligations, and codec/patent considerations.

Portal Clock and Downloads fixtures are personal media. Keep demo files, generated renditions, snapshots, screenshots, traces, and credentials out of source control and distributions.
