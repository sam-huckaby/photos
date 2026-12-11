#!/usr/bin/env python3
"""First Ubuntu pilot deployment only. Plan by default; never connects via SSH.

No apt, tunnel edits, shared nginx edits, PostgreSQL administration, upgrades,
real-library indexing or automatic cleanup. Run after building a Linux release.
"""
import argparse
import fcntl
import fnmatch
import hashlib
import importlib.util
import ipaddress
import json
import os
from pathlib import Path
import platform
import pwd
import re
import secrets
import shutil
import shlex
import socket
import stat
import subprocess
import sys
import time
import urllib.request
import urllib.error
import urllib.parse

PREFIX = Path("/opt/photos-pilot")
PILOT = Path("/var/lib/photos-pilot")
ENV = Path("/etc/photos-pilot.env")
BOOTSTRAP = Path("/etc/photos-pilot-bootstrap.env")
UNIT = Path("/etc/systemd/system/photos-pilot.service")
SITE = Path("/etc/nginx/sites-available/photos-pilot.conf")
ENABLED = Path("/etc/nginx/sites-enabled/photos-pilot.conf")
STATE = PILOT / "deployment.json"
HOST = "photos.huckaby.family"
APP_PORT = 18088
SERVICE = "photos-pilot.service"
DIAGNOSTICS = False
PROPERTIES = [
    "User=photos", "Group=photos", "UMask=0077", "NoNewPrivileges=true",
    "PrivateTmp=true", "ProtectSystem=strict", "ProtectHome=true",
    "PrivateDevices=true", "ProtectKernelTunables=true", "ProtectKernelModules=true",
    "ProtectControlGroups=true", "RestrictSUIDSGID=true", "LockPersonality=true",
    f"ReadWritePaths={PILOT}/state {PILOT}/cache {PILOT}/originals {PILOT}/demo-media {PILOT}/deploy-snapshots",
    "Nice=10", "IOSchedulingClass=best-effort", "IOSchedulingPriority=7",
    "MemoryHigh=768M", "MemoryMax=2G", "CPUQuota=150%",
]


class Refused(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Refused(message)


def run(argv, *, env=None, timeout=120, allowed=(0,)):
    # Do not dump nginx -T, environments, SQL or captured application output.
    result = subprocess.run([str(arg) for arg in argv], text=True, capture_output=True,
                            timeout=timeout, env=env or {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"})
    if result.returncode not in allowed:
        detail = ""
        if DIAGNOSTICS:
            report = PILOT / ("deployment-error-" + secrets.token_hex(8) + ".txt")
            new_file(report, result.stdout + "\n" + result.stderr)
            detail = f"; private diagnostic: {report} (review locally; may contain secrets)"
        raise Refused(f"{Path(argv[0]).name} failed{detail}")
    return result.stdout.strip()


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def private_file(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o077,
            f"Expected a root-owned private regular file: {path}")


def safe_directory(path):
    require(path.is_dir() and path.resolve() == path and path.stat().st_uid == 0
            and not path.stat().st_mode & 0o022, f"Unsafe or missing shared directory: {path}")


def new_file(path, text, mode=0o600):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "w") as output:
        output.write(text)
        output.flush()
        os.fsync(output.fileno())
    sync_directory(path.parent)


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def save(state):
    temp = STATE.with_name(".deployment-" + secrets.token_hex(8))
    new_file(temp, json.dumps(state, indent=2) + "\n")
    temp.replace(STATE)
    sync_directory(STATE.parent)


def service_text():
    properties = "\n".join(PROPERTIES)
    return f"""# Photos pilot deployment v1; dedicated demo service only.
[Unit]
Description=Photos copied-library pilot
After=postgresql@18-photos_pilot.service
Requires=postgresql@18-photos_pilot.service
RequiresMountsFor={PILOT}

[Service]
Type=simple
WorkingDirectory={PREFIX}/current
EnvironmentFile={ENV}
EnvironmentFile=-{BOOTSTRAP}
Environment=PATH={PREFIX}/current/deploy/media-sandbox:/usr/bin:/bin
ExecStart={PREFIX}/current/bin/photos --require-marker serve --bind 127.0.0.1:{APP_PORT} --web {PREFIX}/current/web/dist
{properties}
Restart=on-failure
RestartSec=5
TimeoutStopSec=45
KillMode=control-group

[Install]
WantedBy=multi-user.target
"""


def listener(value):
    """Canonical plain HTTP socket; no names, options, TLS or config syntax."""
    require(isinstance(value, str) and value and not re.search(r"[\s;{}'\"#$]", value),
            "Use a numeric existing HTTP listen address without options")
    if value.isascii() and value.isdigit():
        address, port = "0.0.0.0", int(value)
    elif value.startswith("["):
        match = re.fullmatch(r"\[([0-9A-Fa-f:]+)\]:([0-9]+)", value)
        require(match is not None, "Invalid IPv6 listener")
        address, port = str(ipaddress.IPv6Address(match[1])), int(match[2])
    else:
        match = re.fullmatch(r"([0-9.]+|\*):([0-9]+)", value)
        require(match is not None, "Invalid IPv4 listener")
        address = "0.0.0.0" if match[1] == "*" else str(ipaddress.IPv4Address(match[1]))
        port = int(match[2])
    require(1 <= port <= 65535 and port != APP_PORT, "Invalid nginx port or collision with Rust app")
    canonical = str(port) if address == "0.0.0.0" else (
        f"[{address}]:{port}" if ":" in address else f"{address}:{port}")
    return canonical, address, port


def listen_declarations(effective):
    lexer = shlex.shlex(effective, posix=False, punctuation_chars="{};")
    lexer.whitespace_split = True
    declarations, statement = [], []
    for token in lexer:
        if token and all(char in "{};" for char in token):
            for char in token:
                require(not (char == "{" and statement[:1] in (["stream"], ["mail"])),
                        "nginx stream/mail contexts require manual HTTP listener review")
                if char == ";" and statement[:1] == ["listen"]:
                    declarations.append(statement[1:])
                statement = []
        else:
            statement.append(token)
    return declarations


def existing_http_listeners(effective):
    # Deliberately narrow: complex socket options and TLS need manual review,
    # rather than silently changing the shared listener's protocol/options.
    sockets, blocked = set(), set()
    declarations = listen_declarations(effective)
    for parts in declarations:
        if not parts:
            continue
        try:
            canonical, _, _ = listener(parts[0])
        except (Refused, ValueError):
            continue
        if set(parts[1:]) - {"default_server"}:
            blocked.add(canonical)
        else:
            sockets.add(canonical)
    return sorted(sockets - blocked)


def selected_listeners(values, effective=None):
    require(values, "Inspect nginx, then specify existing HTTP sockets with --nginx-listen")
    result = [listener(value)[0] for value in values]
    require(len(result) == len(set(result)), "Duplicate nginx socket selection")
    if effective is not None:
        require(set(result) <= set(existing_http_listeners(effective)),
                "Selected socket is not an existing simple HTTP listener; TLS/options require manual review")
        defaults = set()
        for parts in listen_declarations(effective):
            if parts and "default_server" in parts[1:]:
                try:
                    defaults.add(listener(parts[0])[0])
                except (Refused, ValueError):
                    continue
        require(set(result) <= defaults,
                "Selected socket has an implicit default host; include-order review is required before adding a site")
    return result


def site_text(listeners):
    directives = "\n".join("    listen " + value + ";" for value in selected_listeners(listeners))
    # No trust of caller-supplied forwarded headers or shared real-IP changes.
    return f"""# Photos pilot deployment v2. Existing nginx sockets; no new listener.
limit_req_zone $binary_remote_addr zone=photos_pilot_login:1m rate=5r/m;
server {{
{directives}
    server_name {HOST};
    if ($host != {HOST}) {{ return 444; }}
    client_max_body_size 8m;
    access_log off;
    error_log /dev/null;
    limit_req_status 429;
    location ~ ^/api/v1/auth/(login|bootstrap)$ {{
        limit_req zone=photos_pilot_login burst=5 nodelay;
        proxy_pass http://127.0.0.1:{APP_PORT};
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header X-Forwarded-For $remote_addr;
    }}
    location / {{
        proxy_pass http://127.0.0.1:{APP_PORT};
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_request_buffering off;
        proxy_read_timeout 300s;
    }}
}}
"""


def environment():
    private_file(ENV)
    values = {}
    for line in ENV.read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        key, value = line.split("=", 1)
        require(key not in values, "Duplicate pilot environment key")
        values[key] = value
    expected = {
        "PHOTOS_DATABASE_SCHEMA": "photos", "PHOTOS_PG_BIN": "/usr/lib/postgresql/18/bin",
        "PHOTOS_DATA": str(PILOT / "state"), "PHOTOS_CACHE": str(PILOT / "cache"),
        "PHOTOS_ORIGINALS": str(PILOT / "originals"),
        "PHOTOS_INGEST_ROOTS": str(PILOT / "demo-media"), "PHOTOS_REQUIRE_MARKER": "true",
    }
    require(all(values.get(k) == v for k, v in expected.items()), "Pilot paths/schema changed; review manually")
    require(set(values) == set(expected) | {"PHOTOS_DATABASE_URL", "PHOTOS_RESERVE_BYTES", "PHOTOS_CACHE_LIMIT_BYTES"},
            "Unexpected environment keys (visual search must remain disabled)")
    require(re.fullmatch(r"postgresql://photos_pilot:[A-Za-z0-9_-]+@127\.0\.0\.1:55432/photos_pilot\?sslmode=disable",
                         values["PHOTOS_DATABASE_URL"]) is not None, "Not the isolated pilot database")
    require(all(values[k].isdigit() and int(values[k]) > 0 for k in
                ("PHOTOS_RESERVE_BYTES", "PHOTOS_CACHE_LIMIT_BYTES")), "Invalid storage limits")
    return values


def database_query(statement):
    values = environment()
    url = urllib.parse.urlsplit(values["PHOTOS_DATABASE_URL"])
    return run(["/usr/lib/postgresql/18/bin/psql", "-X", "-w", "-A", "-t",
                "-v", "ON_ERROR_STOP=1", "-c", statement],
               env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "PGHOST": "127.0.0.1",
                    "PGPORT": "55432", "PGUSER": "photos_pilot", "PGDATABASE": "photos_pilot",
                    "PGPASSWORD": urllib.parse.unquote(url.password), "PGSSLMODE": "disable",
                    "PGCONNECT_TIMEOUT": "5"})


def prerequisites(*, runtime=True):
    require(platform.system() == "Linux" and os.geteuid() == 0, "Run on Ubuntu with sudo; plan is available on the Mac")
    safe_directory(PILOT)
    private_file(PILOT / "setup-state.json")
    setup = json.loads((PILOT / "setup-state.json").read_text())
    require(setup.get("completed_at") and re.fullmatch("[a-f0-9]{24}", setup.get("id", "")),
            "Completed pilot bootstrap required")
    user = pwd.getpwnam("photos")
    require(user.pw_uid != 0 and user.pw_gecos == "photos-pilot-setup-" + setup["id"]
            and user.pw_shell in ("/usr/sbin/nologin", "/sbin/nologin"), "Unexpected photos account")
    if not runtime:
        # Withdrawal must remain possible when PostgreSQL or a data mount is
        # unhealthy. Service/site ownership is still checked by control().
        return setup, user
    environment()
    for name in ("state", "cache", "originals", "demo-media"):
        path = PILOT / name
        require(path.is_dir() and path.resolve() == path and path.stat().st_uid == user.pw_uid
                and not path.stat().st_mode & 0o077, "Unexpected pilot directory ownership/permissions")
        require(run(["findmnt", "-rn", "-T", path, "-o", "FSTYPE"]) == "ext4", "Pilot storage is no longer ext4")
    for tool in ("/usr/bin/bwrap", "/usr/bin/ffmpeg", "/usr/bin/ffprobe"):
        require(Path(tool).is_file(), f"Missing prerequisite: {tool}")
    require(run(["systemctl", "is-active", "postgresql@18-photos_pilot.service"]) == "active",
            "Pilot PostgreSQL must be active")
    return setup, user


def free_port(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        try:
            listener.bind(("127.0.0.1", port))
        except OSError as error:
            raise Refused(f"Loopback port {port} is occupied; no process will be stopped") from error


def nginx_inventory():
    for directory in (SITE.parent, ENABLED.parent):
        safe_directory(directory)
    run(["nginx", "-t"])
    effective = run(["nginx", "-T"])
    require(re.search(r"^\s*include\s+/etc/nginx/sites-enabled/\*\s*;", effective, re.M),
            "No standard sites-enabled include found; shared nginx configuration will not be edited")
    for include in re.findall(r"^\s*include\s+([^;]+);", effective, re.M):
        pattern = include.strip().strip("'\"")
        require("$" not in pattern, "Dynamic nginx include requires manual review")
        if not pattern.startswith("/"):
            pattern = "/etc/nginx/" + pattern
        require(not fnmatch.fnmatch(str(SITE), pattern),
                "nginx already includes the available-site path; cannot safely stage a disabled site")
    return effective, hashlib.sha256(effective.encode()).hexdigest()


def initial_checks(listeners):
    safe_directory(PREFIX.parent)
    require(not PREFIX.exists() and not PREFIX.is_symlink(), "Application prefix already exists")
    for path in (UNIT, SITE, ENABLED, BOOTSTRAP):
        require(not path.exists() and not path.is_symlink(), f"Photos-specific path collision: {path}")
    safe_directory(UNIT.parent)
    for name in ("state", "originals"):
        require(not any((PILOT / name).iterdir()), "First installation requires empty pilot state/originals; existing data will not be adopted")
    require(database_query("SELECT count(*) FROM pg_namespace WHERE nspname='photos';") == "0",
            "Application schema already exists; first-install migrations will not be run over an existing catalog")
    require(run(["systemctl", "show", SERVICE, "--property=LoadState", "--value"], allowed=(0, 1, 4)) == "not-found",
            "An existing Photos unit/alias must not be replaced")
    free_port(APP_PORT)
    effective, fingerprint = nginx_inventory()
    selected_listeners(listeners, effective)
    require(HOST not in effective and "photos_pilot_login" not in effective,
            "Existing hostname/rate-limit zone found in nginx; review rather than replace")
    return fingerprint


def release_tool():
    spec = importlib.util.spec_from_file_location("photos_release", Path(__file__).with_name("release.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def checked_release(directory):
    info = release_tool().verify(directory, linux=True)
    expected = {"x86_64": "x86_64-linux", "aarch64": "aarch64-linux"}.get(platform.machine())
    require(info["target"] == expected, "Release architecture differs from this Linux host")
    return info


def load_state(setup):
    private_file(STATE)
    state = json.loads(STATE.read_text())
    require(state.get("format") == "photos-pilot-deployment-v1" and state.get("setup_id") == setup["id"]
            and re.fullmatch(r"photos-[a-f0-9]{20}", state.get("release", "")), "Deployment identity mismatch")
    require(state.get("routing_version") == 2, "Legacy extra-listener deployment requires manual review; no automatic conversion")
    selected_listeners(state.get("nginx_listeners"))
    safe_directory(PREFIX)
    private_file(PREFIX / "deployment-owner.json")
    require(json.loads((PREFIX / "deployment-owner.json").read_text()) == {"setup_id": setup["id"]},
            "Application prefix is not owned by this deployment")
    return state


def verify_owned(state):
    directory = PREFIX / "releases" / state["release"]
    info = checked_release(directory)
    require(info["id"] == state["release"], "Staged release changed")
    immutable_release(directory)
    require((PREFIX / "current").is_symlink() and (PREFIX / "current").resolve() == directory,
            "Current release link changed")
    for path, text in ((UNIT, service_text()), (SITE, site_text(state["nginx_listeners"]))):
        require(path.is_file() and not path.is_symlink() and path.stat().st_uid == 0
                and not path.stat().st_mode & 0o022 and path.read_text() == text,
                f"Deployment configuration changed: {path}")
    if not state.get("bootstrap_disabled"):
        private_file(BOOTSTRAP)
        require(digest(BOOTSTRAP) == state.get("bootstrap_sha256"), "Bootstrap file changed")
    else:
        require(not BOOTSTRAP.exists() and not BOOTSTRAP.is_symlink(), "Bootstrap environment unexpectedly restored")
    return directory


def immutable_release(directory):
    safe_directory(directory.parent)
    for path in [directory, *directory.rglob("*")]:
        require(not path.is_symlink() and path.stat().st_uid == 0 and not path.stat().st_mode & 0o022,
                "Release must be root-owned and immutable to the application")


def transient(directory, command, *, timeout=180):
    argv = ["systemd-run", "--quiet", "--wait", "--pipe", "--collect",
            "--unit=photos-pilot-task-" + secrets.token_hex(6)]
    for prop in [*PROPERTIES, f"WorkingDirectory={directory}", f"EnvironmentFile={ENV}",
                 f"Environment=PATH={directory}/deploy/media-sandbox:/usr/bin:/bin"]:
        argv += ["--property=" + prop]
    return run([*argv, "--", *command], timeout=timeout)


def sandbox_smoke(directory):
    for tool in ("ffmpeg", "ffprobe"):
        output = transient(directory, [directory / "deploy/media-sandbox" / tool, "-version"])
        version = re.search(tool + r" version (?:n)?(\d+)", output)
        require(version and int(version[1]) >= 8, f"{tool} 8+ is required")
    fixtures = sorted((PILOT / "demo-media").rglob("*"))
    source = next((p for p in fixtures if p.suffix.lower() in (".jpg", ".jpeg") and p.is_file() and not p.is_symlink()), None)
    require(source is not None and source.resolve() == source, "A canonical demo JPEG is required for the parser smoke test")
    transient(directory, [directory / "deploy/media-sandbox/ffprobe", "-v", "error",
                          "-show_format", "-show_streams", "-of", "json", source])
    output = PILOT / "cache" / ("deployment-smoke-" + secrets.token_hex(8) + ".jpg")
    transient(directory, [directory / "deploy/media-sandbox/ffmpeg", "-nostdin", "-v", "error",
                          "-n", "-threads", "1", "-i", source, "-frames:v", "1", "-threads", "1", output])
    require(output.is_file() and output.stat().st_size > 0, "Sandbox preview generation failed")


def install(args, setup, user):
    listeners = selected_listeners(args.nginx_listen)
    require(args.release is not None, "install/check requires --release pointing to a built Linux bundle")
    info = checked_release(args.release)
    require(info["schema_version"] == 5, "This initial pilot installer was reviewed for schema 5 only")
    values = environment()
    require(shutil.disk_usage(PILOT).free > int(values["PHOTOS_RESERVE_BYTES"]) + 1024**3,
            "Insufficient pilot reserve plus deployment headroom")
    if STATE.exists():
        require(args.resume, "Deployment state exists; inspect it before explicit --resume")
        state = load_state(setup)
        require(state["release"] == info["id"] and not state.get("installed"), "Only the same incomplete installation may resume")
        require(state["nginx_listeners"] == listeners, "Resume must keep the same nginx socket selection")
        require(nginx_inventory()[1] == state["nginx_baseline"], "Shared nginx config changed since preflight")
    else:
        require(not args.resume, "No deployment exists to resume")
        fingerprint = initial_checks(listeners)
        state = {"format": "photos-pilot-deployment-v1", "setup_id": setup["id"],
                 "release": info["id"], "nginx_baseline": fingerprint,
                 "routing_version": 2, "nginx_listeners": listeners}
        # Journal first. A crash before prefix ownership is recorded requires
        # manual review, never automatic adoption or directory deletion.
        save(state)
        PREFIX.mkdir(mode=0o755)
        new_file(PREFIX / "deployment-owner.json", json.dumps({"setup_id": setup["id"]}))
    load = run(["systemctl", "show", SERVICE, "--property=LoadState", "--value"], allowed=(0, 1, 4))
    if load != "not-found":
        require(load == "loaded" and UNIT.is_file() and not UNIT.is_symlink()
                and UNIT.stat().st_uid == 0 and not UNIT.stat().st_mode & 0o022
                and UNIT.read_text() == service_text(), "Unexpected unit appeared during install")
        require(run(["systemctl", "show", SERVICE, "--property=FragmentPath", "--value"]) == str(UNIT)
                and run(["systemctl", "show", SERVICE, "--property=DropInPaths", "--value"]) == "",
                "Unexpected loaded unit or drop-ins")
        require(run(["systemctl", "show", SERVICE, "--property=ActiveState", "--value"]) in ("inactive", "failed"),
                "Photos must be stopped before offline initialization")
    free_port(APP_PORT)
    snapshots = PILOT / "deploy-snapshots"
    if not snapshots.exists():
        snapshots.mkdir(mode=0o700)
        os.chown(snapshots, user.pw_uid, user.pw_gid)
    require(snapshots.is_dir() and snapshots.resolve() == snapshots and snapshots.stat().st_uid == user.pw_uid
            and not snapshots.stat().st_mode & 0o077, "Unexpected snapshot directory")
    staged = PREFIX / "releases" / info["id"]
    if staged.exists():
        require(state.get("staged") and checked_release(staged) == info,
                "Partial/unmarked staged release requires manual review")
    else:
        release_tool().stage(args.release, PREFIX)
        state["staged"] = True
        save(state)
    immutable_release(staged)
    sandbox_smoke(staged)  # Fail closed; never install an AppArmor bypass.
    marker = PILOT / "originals/.photos-library"
    if not marker.exists():
        transient(staged, [staged / "bin/photos", "init-storage"])
    require(marker.is_file() and not marker.is_symlink() and marker.stat().st_uid == user.pw_uid
            and marker.stat().st_size == 0, "Unexpected managed-storage marker")
    transient(staged, [staged / "bin/photos", "doctor"])
    snapshot = snapshots / info["id"]
    if not snapshot.exists():
        transient(staged, [staged / "bin/photos", "backup", snapshot, "--include-originals"], timeout=600)
    # Existing snapshot validity is enforced by the existing guarded activator.
    run(["/usr/bin/python3", "-I", staged / "scripts/release.py", "activate", info["id"],
         "--prefix", PREFIX, "--state", PILOT / "state", "--backup", snapshot, "--execute"],
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C", **values})
    for path, text in ((UNIT, service_text()), (SITE, site_text(listeners))):
        if path.exists() or path.is_symlink():
            require(state.get("files_intended") and not path.is_symlink() and path.read_text() == text,
                    "Existing service/site will not be replaced")
            require(path.stat().st_uid == 0 and not path.stat().st_mode & 0o022,
                    "Service/site ownership or permissions changed")
        else:
            state["files_intended"] = True
            save(state)
            new_file(path, text, 0o644)
    if not BOOTSTRAP.exists():
        require(not BOOTSTRAP.is_symlink(), "Bootstrap file collision")
        new_file(BOOTSTRAP, "PHOTOS_BOOTSTRAP_TOKEN=" + secrets.token_urlsafe(32) + "\n")
        state["bootstrap_sha256"] = digest(BOOTSTRAP)
        save(state)
    private_file(BOOTSTRAP)
    require(digest(BOOTSTRAP) == state.get("bootstrap_sha256"), "Unexpected bootstrap file; review manually")
    run(["systemd-analyze", "verify", UNIT])
    run(["systemctl", "daemon-reload"])  # Does not restart any running service.
    state["installed"] = True
    save(state)
    print("Installed, NOT started. nginx site is NOT enabled. Initial snapshot is local, not independent protection.")


def ready(port, host=None, address="127.0.0.1"):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    headers = {"Host": host} if host else {}
    address = f"[{address}]" if ":" in address else address
    request = urllib.request.Request(f"http://{address}:{port}/api/v1/ready", headers=headers)
    with opener.open(request, timeout=5) as response:
        require(response.status == 200, "Readiness did not return HTTP 200")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def wait_ready():
    for attempt in range(20):
        try:
            ready(APP_PORT)
            return
        except (OSError, Refused):
            if attempt == 19:
                raise Refused("Photos readiness failed; inspect/stop photos-pilot.service (its configured on-failure restart policy may be active)")
            time.sleep(0.5)


def control(action, state, ingress_confirmed):
    require(state.get("installed"), "Installation has not completed")
    directory = verify_owned(state)
    require(run(["systemctl", "show", SERVICE, "--property=FragmentPath", "--value"]) == str(UNIT),
            "Loaded service fragment changed")
    require(run(["systemctl", "show", SERVICE, "--property=DropInPaths", "--value"]) == "",
            "Unexpected service drop-ins; review rather than override")
    if action == "start":
        free_port(APP_PORT)
        sandbox_smoke(directory)
        run(["systemctl", "start", SERVICE])
        wait_ready()
        run(["systemctl", "enable", SERVICE])
        state["started"] = True
        state["boot_enabled"] = True
        save(state)
        print("Photos is ready on loopback and enabled at boot; nginx/tunnel remain unchanged.")
    elif action == "enable-proxy":
        require(ingress_confirmed, "Review private tunnel/Access policy, then pass --confirm-private-ingress")
        require(state.get("bootstrap_disabled"), "Create the administrator over SSH forwarding and finish-bootstrap before ingress")
        ready(APP_PORT)
        require(not ENABLED.exists() and not ENABLED.is_symlink(), "Existing enabled-site path refused")
        effective, fingerprint = nginx_inventory()
        require(fingerprint == state["nginx_baseline"], "nginx changed since installation; shared config will not be overwritten")
        listeners = selected_listeners(state["nginx_listeners"], effective)
        state["proxy_intended"] = True
        save(state)
        ENABLED.symlink_to(SITE)
        sync_directory(ENABLED.parent)
        try:
            run(["nginx", "-t"])
        except BaseException:
            # Only withdraw the exact link we just added. No shared-file rollback.
            if ENABLED.is_symlink() and os.readlink(ENABLED) == str(SITE):
                ENABLED.unlink()
            raise
        run(["systemctl", "reload", "nginx"])
        state["proxy_enabled"] = True
        save(state)
        for value in listeners:
            _, address, port = listener(value)
            address = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(address, address)
            ready(port, HOST, address)
        print(f"nginx site ready for {HOST} -> 127.0.0.1:{APP_PORT} on existing sockets: {', '.join(listeners)}")
        print("Existing nginx sites and tunnel routes remain unchanged.")
    elif action == "disable-proxy":
        require(state.get("proxy_intended") and ENABLED.is_symlink() and os.readlink(ENABLED) == str(SITE),
                "Only this deployment's enabled-site link may be removed")
        ENABLED.unlink()
        run(["nginx", "-t"])
        run(["systemctl", "reload", "nginx"])
        state["proxy_enabled"] = False
        save(state)
        print("Only the Photos nginx link was disabled; no tunnel/shared-file edits.")
    elif action == "stop":
        run(["systemctl", "stop", SERVICE])
        print("Stopped only photos-pilot.service. Database, files, nginx and other apps retained.")
    elif action == "finish-bootstrap":
        require(not state.get("bootstrap_disabled"), "Bootstrap is already disabled")
        count = database_query("SELECT count(*) FROM photos.users WHERE admin=1;")
        require(count.isdigit() and int(count) > 0, "No administrator exists; bootstrap token retained")
        disabled = BOOTSTRAP.with_name(BOOTSTRAP.name + ".disabled")
        require(not disabled.exists() and not disabled.is_symlink(), "Disabled-token path collision")
        os.link(BOOTSTRAP, disabled)  # Exclusive, preserving mode; never overwrite.
        BOOTSTRAP.unlink()
        state["bootstrap_disabled"] = True
        save(state)
        run(["systemctl", "restart", SERVICE])  # Only our verified Photos unit.
        wait_ready()
        print("Bootstrap removed from Photos runtime; disabled token retained root-private.")
    elif action == "enable-boot":
        require(state.get("bootstrap_disabled"), "Finish administrator bootstrap first")
        ready(APP_PORT)
        run(["systemctl", "enable", SERVICE])
        print("Enabled only photos-pilot.service at boot.")


def main():
    global DIAGNOSTICS
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["plan", "inspect-nginx", "check", "install", "start", "finish-bootstrap", "enable-boot",
                                          "enable-proxy", "disable-proxy", "stop"], nargs="?", default="plan")
    parser.add_argument("--release", type=Path)
    parser.add_argument("--nginx-listen", action="append",
                        help="Existing simple HTTP socket; repeat for IPv4/IPv6 after inspect-nginx")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--confirm-private-ingress", action="store_true")
    args = parser.parse_args()
    print(f"Photos pilot: existing nginx -> {HOST} -> Rust 127.0.0.1:{APP_PORT}; no extra nginx listener")
    print("start will enable only photos-pilot.service at boot after readiness passes.")
    print(f"Only {PREFIX}, {UNIT}, {SITE}, {ENABLED}, {STATE}, and Photos bootstrap/runtime/snapshot files are in scope.")
    print("No package installs/upgrades, shared nginx edits, tunnel edits, PostgreSQL administration, /mnt/Media access or real-library indexing.")
    if args.action == "plan" or (args.action not in ("check", "inspect-nginx") and not args.execute):
        print("PLAN ONLY. See docs/server-pilot-deployment.md for build, checks and separate activation steps.")
        return
    if args.action == "inspect-nginx":
        require(platform.system() == "Linux" and os.geteuid() == 0, "Inspect on the Ubuntu host with sudo")
        effective, fingerprint = nginx_inventory()
        print("Existing simple HTTP sockets (select those used by your tunnel's nginx origin):")
        for value in existing_http_listeners(effective):
            print("  --nginx-listen " + value)
        print("Effective configuration SHA-256: " + fingerprint)
        print("TLS/complex listener options are not auto-configured. No files/services changed.")
        return
    setup, user = prerequisites(runtime=args.action not in ("stop", "disable-proxy"))
    if args.action == "check":
        require(args.release is not None, "--release is required")
        checked_release(args.release)
        initial_checks(selected_listeners(args.nginx_listen))
        print("Read-only preflight passed. Sandboxes still need execution under service restrictions during install.")
        return
    require(sys.stdin.isatty(), "Interactive confirmation required")
    phrase = "PHOTOS PILOT " + args.action.upper()
    require(input(f"Type {phrase} to continue: ").strip() == phrase, "Cancelled")
    DIAGNOSTICS = True
    os.umask(0o022)
    fd = os.open(PILOT / "deployment.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action == "install":
            install(args, setup, user)
        else:
            control(args.action, load_state(setup), args.confirm_private_ingress)


if __name__ == "__main__":
    try:
        main()
    except (Refused, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print("Deployment stopped: " + (str(error) if isinstance(error, Refused) else type(error).__name__), file=sys.stderr)
        print("No broad rollback/deletion attempted. Inspect Photos-specific state/logs before retrying; shared services were not targeted.", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print("\nCancelled; inspect Photos-specific state before retrying.", file=sys.stderr)
        sys.exit(130)
