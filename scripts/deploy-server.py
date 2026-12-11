#!/usr/bin/env python3
"""First Ubuntu Photos deployment. Plan by default; never connects via SSH.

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

sys.dont_write_bytecode = True
PREFIX = Path("/opt/photos")
STORAGE = Path("/var/lib/photos")
ENV = Path("/etc/photos.env")
BOOTSTRAP = Path("/etc/photos-bootstrap.env")
UNIT = Path("/etc/systemd/system/photos.service")
SITE = Path("/etc/nginx/sites-available/photos.conf")
ENABLED = Path("/etc/nginx/sites-enabled/zz-photos.conf")
STATE = STORAGE / "deployment.json"
HOST = ACCESS = CERT = KEY = LAN = None
ALLOWED_CIDRS = []
CONFIG = None
NGINX_SOCKETS = ["80", "[::]:80", "443", "[::]:443"]
APP_PORT = 18088
SERVICE = "photos.service"
DIAGNOSTICS = False
PROPERTIES = [
    "User=photos", "Group=photos", "UMask=0077", "NoNewPrivileges=true",
    "PrivateTmp=true", "ProtectSystem=strict", "ProtectHome=true",
    # ProtectKernelTunables creates locked /proc submounts that prevent bwrap's
    # fresh PID-namespace procfs mount on Ubuntu. Keep sysfs read-only without
    # masking host /proc; the unprivileged wrappers still unshare/drop all caps.
    "PrivateDevices=true", "ProtectKernelTunables=false", "ReadOnlyPaths=/sys", "ProtectKernelModules=true",
    "ProtectControlGroups=true", "RestrictSUIDSGID=true", "LockPersonality=true",
    f"ReadWritePaths={STORAGE}/state {STORAGE}/cache {STORAGE}/originals {STORAGE}/demo-media {STORAGE}/deploy-snapshots",
    "Nice=10", "IOSchedulingClass=best-effort", "IOSchedulingPriority=7",
    "MemoryHigh=768M", "MemoryMax=2G", "CPUQuota=150%",
]


class Refused(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Refused(message)


def validate_config(values):
    keys = {"hostname", "probe_address", "allowed_cidrs", "access_include", "tls_certificate", "tls_key"}
    require(isinstance(values, dict) and set(values) == keys, "Supply all six deployment settings; unknown settings are refused")
    host = values["hostname"]
    require(isinstance(host, str) and len(host) <= 253 and "." in host
            and all(re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
                    for label in host.split(".")), "Hostname must be a DNS name, without scheme/port/config syntax")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise Refused("Use a DNS hostname, not an IP address")
    require(isinstance(values["probe_address"], str), "Probe address must be an IP literal")
    probe = ipaddress.ip_address(values["probe_address"])
    require(not (probe.is_loopback or probe.is_unspecified or probe.is_multicast or "%" in str(probe)),
            "Probe through a concrete allowed server address, not loopback/unspecified/multicast")
    cidrs = values["allowed_cidrs"]
    require(isinstance(cidrs, list) and cidrs and all(isinstance(value, str) for value in cidrs),
            "Pass at least one reviewed allowed CIDR")
    networks = [ipaddress.ip_network(value, strict=True) for value in cidrs]
    for net in networks:
        loopback = ipaddress.ip_network("127.0.0.0/8" if net.version == 4 else "::1/128")
        require(net.prefixlen > 0 and not net.overlaps(loopback) and not net.is_multicast,
                "Default routes, loopback and multicast allowlists are refused")
    require(any(probe in net for net in networks), "Probe address must belong to a passed-in allowed CIDR")
    normalized = {"hostname": host.lower(), "probe_address": str(probe),
                  "allowed_cidrs": [str(net) for net in networks]}
    require(len(set(normalized["allowed_cidrs"])) == len(networks), "Duplicate CIDRs refused")
    for key in ("access_include", "tls_certificate", "tls_key"):
        value = values[key]
        require(isinstance(value, str) and re.fullmatch(r"/[A-Za-z0-9_./-]+", value)
                and Path(value).name and str(Path(value)) == value and ".." not in Path(value).parts,
                "Deployment paths must be absolute paths without whitespace/config metacharacters")
        normalized[key] = value
    return normalized


def apply_config(values):
    global HOST, ACCESS, CERT, KEY, LAN, ALLOWED_CIDRS, CONFIG
    normalized = validate_config(values)
    if CONFIG is not None:
        require(CONFIG == normalized, "Passed-in configuration differs from saved deployment; no automatic reconfiguration")
    CONFIG = normalized
    HOST, LAN = normalized["hostname"], normalized["probe_address"]
    ACCESS, CERT, KEY = (Path(normalized[key]) for key in ("access_include", "tls_certificate", "tls_key"))
    ALLOWED_CIDRS = normalized["allowed_cidrs"]
    return normalized


def current_config():
    return validate_config({"hostname": HOST, "probe_address": LAN, "allowed_cidrs": ALLOWED_CIDRS,
                            "access_include": str(ACCESS), "tls_certificate": str(CERT), "tls_key": str(KEY)})


def run(argv, *, env=None, timeout=120, allowed=(0,)):
    # Do not dump nginx -T, environments, SQL or captured application output.
    result = subprocess.run([str(arg) for arg in argv], text=True, capture_output=True,
                            timeout=timeout, env=env or {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"})
    if result.returncode not in allowed:
        detail = ""
        if DIAGNOSTICS:
            report = STORAGE / ("deployment-error-" + secrets.token_hex(8) + ".txt")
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


def service_text(roots=None):
    roots = source_roots() if roots is None else validate_source_roots(roots)
    properties = "\n".join(runtime_properties(roots))
    mounts = " ".join([str(STORAGE), *[entry["path"] for entry in roots]])
    guard = ""
    if roots:
        # The + applies ONLY to this root-owned, check-only guard: it must see
        # host mounts/devices rather than systemd's per-path bind namespace.
        # The application still receives every unprivileged hardening property.
        guard = f"ExecStartPre=+/usr/bin/python3 -B -I {PREFIX}/source-roots-guard.py --spec {source_guard().encode(roots)} --pending {STORAGE}/source-roots.pending\n"
        guard += f"ExecStartPre=/usr/bin/python3 -B -I {PREFIX}/source-roots-guard.py --spec {source_guard().encode(roots)} --access-only --pending {STORAGE}/source-roots.pending\n"
    return f"""# Photos deployment v1.
[Unit]
Description=Photos
After=postgresql@18-photos.service
Requires=postgresql@18-photos.service
RequiresMountsFor={mounts}

[Service]
Type=simple
WorkingDirectory={PREFIX}/current
EnvironmentFile={ENV}
EnvironmentFile=-{BOOTSTRAP}
Environment=PATH={PREFIX}/current/deploy/media-sandbox:/usr/bin:/bin
{guard}ExecStart={PREFIX}/current/bin/photos --require-marker serve --bind 127.0.0.1:{APP_PORT} --web {PREFIX}/current/web/dist
{properties}
Restart=on-failure
RestartSec=5
TimeoutStopSec=45
KillMode=control-group

[Install]
WantedBy=multi-user.target
"""


def listener(value):
    """Canonical numeric socket; protocol options are validated separately."""
    require(isinstance(value, str) and value and not re.search(r"[\s;{}'\"#$]", value),
            "Use a numeric existing listen address without options")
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


def existing_https_listeners(effective):
    sockets, blocked = set(), set()
    for parts in listen_declarations(effective):
        if not parts:
            continue
        try:
            canonical, _, _ = listener(parts[0])
        except (Refused, ValueError):
            continue
        if "ssl" in parts[1:] and not set(parts[1:]) - {"ssl", "default_server"}:
            sockets.add(canonical)
        else:
            blocked.add(canonical)
    return sorted(sockets - blocked)


def earlier_site_sockets(effective):
    """Prove an implicit default precedes our new glob entry, without editing it."""
    result = set()
    sections = list(re.finditer(r"^# configuration file (.+):\s*$", effective, re.M))
    for index, section in enumerate(sections):
        path = Path(section[1])
        if path.parent != ENABLED.parent or path.name >= ENABLED.name:
            continue
        body = effective[section.end():sections[index + 1].start() if index + 1 < len(sections) else len(effective)]
        result.update(existing_http_listeners(body))
        result.update(existing_https_listeners(body))
    return result


def selected_listeners(values, effective=None):
    require(values, "HTTP/HTTPS listener selection is missing")
    result = [listener(value)[0] for value in values]
    require(len(result) == len(set(result)), "Duplicate nginx socket selection")
    require(set(result) <= set(NGINX_SOCKETS) and {"80", "443"} <= set(result),
            "Photos requires existing HTTP 80 and HTTPS 443; IPv6 sockets are optional")
    require(("[::]:80" in result) == ("[::]:443" in result), "Select both IPv6 HTTP and HTTPS, or neither")
    if effective is not None:
        http = {value for value in result if listener(value)[2] == 80}
        https = set(result) - http
        require(http <= set(existing_http_listeners(effective)) and https <= set(existing_https_listeners(effective)),
                "Selected HTTP/TLS sockets do not match existing nginx protocol/options; manual review required")
        defaults = set()
        for parts in listen_declarations(effective):
            if parts and "default_server" in parts[1:]:
                try:
                    defaults.add(listener(parts[0])[0])
                except (Refused, ValueError):
                    continue
        require(set(result) <= defaults | earlier_site_sockets(effective),
                "Cannot prove existing default hosts precede Photos; include-order review required")
    return result


def site_text(listeners):
    selected = selected_listeners(listeners)
    http = "\n".join("    listen " + value + ";" for value in selected if listener(value)[2] == 80)
    https = "\n".join("    listen " + value + " ssl;" for value in selected if listener(value)[2] == 443)
    # No trust of caller-supplied forwarded headers or shared real-IP changes.
    return f"""# Photos deployment v3. Existing HTTP/HTTPS sockets and private access.
limit_req_zone $binary_remote_addr zone=photos_login:1m rate=5r/m;
server {{
{http}
    server_name {HOST};
    include {ACCESS};
    access_log off;
    error_log /dev/null;
    return 301 https://{HOST}$request_uri;
}}
server {{
{https}
    server_name {HOST};
    ssl_certificate {CERT};
    ssl_certificate_key {KEY};
    include {ACCESS};
    if ($host != {HOST}) {{ return 444; }}
    client_max_body_size 8m;
    access_log off;
    error_log /dev/null;
    limit_req_status 429;
    location ~ ^/api/v1/auth/(login|bootstrap)$ {{
        limit_req zone=photos_login burst=5 nodelay;
        proxy_pass http://127.0.0.1:{APP_PORT};
        proxy_set_header Host $host;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-For $remote_addr;
    }}
    location / {{
        proxy_pass http://127.0.0.1:{APP_PORT};
        proxy_set_header Host $host;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_request_buffering off;
        proxy_read_timeout 300s;
    }}
}}
"""


def tls_prerequisites(expected_access=None):
    info = ACCESS.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
            "Access include must be a root-owned, nonwritable regular file")
    normalized = re.sub(r"\s+", " ", re.sub(r"#[^\n]*", "", ACCESS.read_text())).strip()
    expected = " ".join(f"allow {value};" for value in ALLOWED_CIDRS) + " deny all;"
    require(normalized == expected, "Private access include differs from the passed-in CIDRs/order; manual review required")
    fingerprint = digest(ACCESS)
    require(expected_access is None or expected_access == fingerprint, "Shared access include changed; no automatic rewrite")
    for path in (CERT, KEY):
        require(path.is_file() and path.stat().st_uid == 0 and not path.stat().st_mode & 0o022,
                "Certificate/key missing or writable by another account")
    require(not KEY.stat().st_mode & 0o007, "TLS private key must not be world-accessible")
    run(["openssl", "x509", "-in", CERT, "-noout", "-checkhost", HOST])
    run(["openssl", "x509", "-in", CERT, "-noout", "-checkend", "86400"])
    run(["openssl", "verify", "-purpose", "sslserver", "-verify_hostname", HOST,
         "-untrusted", CERT, CERT])
    return fingerprint


def source_guard():
    spec = importlib.util.spec_from_file_location("photos_source_guard", Path(__file__).with_name("source-roots-guard.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def source_protected_paths():
    return [STORAGE, PREFIX, Path("/opt"), Path("/etc"), Path("/usr"), Path("/bin"), Path("/sbin"),
            Path("/proc"), Path("/sys"), Path("/dev"), Path("/run"), Path("/boot"),
            Path("/var/lib"), Path("/var/log"), Path("/var/cache"), Path("/var/spool"), Path("/var/backups")]


def validate_source_roots(roots):
    try:
        source_guard().validate(roots)
    except (RuntimeError, ValueError, TypeError) as error:
        raise Refused(str(error)) from error
    protected = source_protected_paths()
    for root in roots:
        path = Path(root["path"])
        require(all(not path.is_relative_to(p) and not p.is_relative_to(path) for p in protected),
                "Additional roots must not overlap application/database/system storage")
    return roots


def source_roots():
    pending = STORAGE / "source-roots.pending"
    require(not pending.exists() and not pending.is_symlink(),
            "Source configuration flag is pending; inspect make status and use make source-recover")
    journal = STORAGE / "source-roots-operation.json"
    if journal.exists() or journal.is_symlink():
        private_file(journal)
        operation = json.loads(journal.read_text())
        require(isinstance(operation, dict) and operation.get("format") == "photos-source-operation-v1"
                and operation.get("phase") in ("complete", "recovered"),
                "Source configuration is pending; run make source-recover before other maintenance")
    path = STORAGE / "source-roots.json"
    if not path.exists():
        require(not path.is_symlink(), "Source receipt cannot be a symlink")
        return []
    safe_directory(PREFIX)
    private_file(path)
    config = json.loads(path.read_text())
    private_file(STORAGE / "setup-state.json")
    setup = json.loads((STORAGE / "setup-state.json").read_text())
    require(isinstance(config, dict) and config.get("format") == "photos-source-roots-v1" and config.get("setup_id") == setup["id"],
            "Source receipt belongs to a different deployment")
    guard = PREFIX / "source-roots-guard.py"
    require(guard.is_file() and not guard.is_symlink() and guard.stat().st_uid == 0
            and not guard.stat().st_mode & 0o022 and digest(guard) == config.get("guard_sha256"),
            "Installed Photos mount guard differs")
    return validate_source_roots(config["roots"])


def runtime_properties(roots=None):
    roots = source_roots() if roots is None else validate_source_roots(roots)
    properties = list(PROPERTIES)
    if roots:
        rw = [entry["path"] for entry in roots if entry["access"] == "read-write"]
        properties = [value + (" " + " ".join(rw) if rw else "") if value.startswith("ReadWritePaths=") else value
                      for value in properties]
        ro = [entry["path"] for entry in roots if entry["access"] == "read-only"]
        if ro:
            properties = [value + " " + " ".join(ro) if value.startswith("ReadOnlyPaths=") else value for value in properties]
    return properties


def verify_source_mounts():
    for entry in source_roots():
        # Root-side identity check before maintenance; runtime access checks run
        # as photos in the service's ExecStartPre or explicit approval probe.
        path = Path(entry["path"])
        require(path.is_dir() and path.resolve() == path, "Approved source root is missing or symlinked")
        require(source_guard().mount_info(path) == {k: entry[k] for k in ("mount", "fstype", "uuid")},
                "Approved source mount target/type/UUID changed; fallback filesystem refused")


def maintenance_properties():
    roots = source_roots()
    properties = runtime_properties(roots)
    if roots:
        properties.append("RequiresMountsFor=" + " ".join(entry["path"] for entry in roots))
    return properties


def validate_environment(text, roots):
    values = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        key, value = line.split("=", 1)
        require(key not in values, "Duplicate Photos environment key")
        values[key] = value
    expected = {
        "PHOTOS_DATABASE_SCHEMA": "photos", "PHOTOS_PG_BIN": "/usr/lib/postgresql/18/bin",
        "PHOTOS_DATA": str(STORAGE / "state"), "PHOTOS_CACHE": str(STORAGE / "cache"),
        "PHOTOS_ORIGINALS": str(STORAGE / "originals"),
        "PHOTOS_INGEST_ROOTS": ":".join([str(STORAGE / "demo-media"), *[entry["path"] for entry in roots]]),
        "PHOTOS_REQUIRE_MARKER": "true",
    }
    require(all(values.get(k) == v for k, v in expected.items()), "Photos paths/schema changed; review manually")
    require(set(values) == set(expected) | {"PHOTOS_DATABASE_URL", "PHOTOS_RESERVE_BYTES", "PHOTOS_CACHE_LIMIT_BYTES"},
            "Unexpected environment keys (visual search must remain disabled)")
    require(re.fullmatch(r"postgresql://photos:[A-Za-z0-9_-]+@127\.0\.0\.1:55432/photos\?sslmode=disable",
                         values["PHOTOS_DATABASE_URL"]) is not None, "Not the isolated Photos database")
    require(all(values[k].isdigit() and int(values[k]) > 0 for k in
                ("PHOTOS_RESERVE_BYTES", "PHOTOS_CACHE_LIMIT_BYTES")), "Invalid storage limits")
    return values


def environment():
    private_file(ENV)
    return validate_environment(ENV.read_text(), source_roots())


def database_query(statement, *, values=None):
    values = environment() if values is None else values
    url = urllib.parse.urlsplit(values["PHOTOS_DATABASE_URL"])
    return run(["/usr/lib/postgresql/18/bin/psql", "-X", "-w", "-A", "-t",
                "-v", "ON_ERROR_STOP=1", "-c", statement],
               env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "PGHOST": "127.0.0.1",
                    "PGPORT": "55432", "PGUSER": "photos", "PGDATABASE": "photos",
                    "PGPASSWORD": urllib.parse.unquote(url.password), "PGSSLMODE": "disable",
                    "PGCONNECT_TIMEOUT": "5"})


def prerequisites(*, runtime=True):
    require(platform.system() == "Linux" and os.geteuid() == 0, "Run on Ubuntu with sudo; plan is available on the Mac")
    safe_directory(STORAGE)
    private_file(STORAGE / "setup-state.json")
    setup = json.loads((STORAGE / "setup-state.json").read_text())
    require(setup.get("format") == "photos-setup-v1" and setup.get("completed_at")
            and re.fullmatch("[a-f0-9]{24}", setup.get("id", "")),
            "Completed Photos bootstrap required")
    user = pwd.getpwnam("photos")
    require(user.pw_uid != 0 and user.pw_gecos == "photos-setup-" + setup["id"]
            and user.pw_shell in ("/usr/sbin/nologin", "/sbin/nologin"), "Unexpected photos account")
    if not runtime:
        # Withdrawal must remain possible when PostgreSQL or a data mount is
        # unhealthy. Service/site ownership is still checked by control().
        return setup, user
    environment()
    verify_source_mounts()
    for name in ("state", "cache", "originals", "demo-media"):
        path = STORAGE / name
        require(path.is_dir() and path.resolve() == path and path.stat().st_uid == user.pw_uid
                and not path.stat().st_mode & 0o077, "Unexpected Photos directory ownership/permissions")
        require(run(["findmnt", "-rn", "-T", path, "-o", "FSTYPE"]) == "ext4", "Photos storage is no longer ext4")
    for tool in ("/usr/bin/bwrap", "/usr/bin/ffmpeg", "/usr/bin/ffprobe"):
        require(Path(tool).is_file(), f"Missing prerequisite: {tool}")
    require(run(["systemctl", "is-active", "postgresql@18-photos.service"]) == "active",
            "Photos PostgreSQL must be active")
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
    require(ipaddress.ip_address(LAN).version == 4 or "[::]:443" in listeners,
            "IPv6 probe requires the existing IPv6 HTTPS listener")
    safe_directory(PREFIX.parent)
    require(not PREFIX.exists() and not PREFIX.is_symlink(), "Application prefix already exists")
    for path in (UNIT, SITE, ENABLED, BOOTSTRAP):
        require(not path.exists() and not path.is_symlink(), f"Photos-specific path collision: {path}")
    safe_directory(UNIT.parent)
    for name in ("state", "originals"):
        require(not any((STORAGE / name).iterdir()), "First installation requires empty Photos state/originals; existing data will not be adopted")
    require(database_query("SELECT count(*) FROM pg_namespace WHERE nspname='photos';") == "0",
            "Application schema already exists; first-install migrations will not be run over an existing catalog")
    require(run(["systemctl", "show", SERVICE, "--property=LoadState", "--value"], allowed=(0, 1, 4)) == "not-found",
            "An existing Photos unit/alias must not be replaced")
    free_port(APP_PORT)
    effective, fingerprint = nginx_inventory()
    selected_listeners(listeners, effective)
    require(HOST not in effective and "photos_login" not in effective,
            "Existing hostname/rate-limit zone found in nginx; review rather than replace")
    tls_prerequisites()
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
    require(state.get("format") == "photos-deployment-v1" and state.get("setup_id") == setup["id"]
            and re.fullmatch(r"photos-[a-f0-9]{20}", state.get("release", "")), "Deployment identity mismatch")
    require(state.get("routing_version") == 4, "Legacy hardcoded deployment requires manual review; no automatic conversion")
    apply_config(state.get("deployment_config"))
    require(re.fullmatch("[a-f0-9]{64}", state.get("access_sha256", "")), "Missing private-access fingerprint")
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
    verify_source_mounts()
    argv = ["systemd-run", "--quiet", "--wait", "--pipe", "--collect",
            "--unit=photos-task-" + secrets.token_hex(6)]
    for prop in [*maintenance_properties(), f"WorkingDirectory={directory}", f"EnvironmentFile={ENV}",
                 f"Environment=PATH={directory}/deploy/media-sandbox:/usr/bin:/bin"]:
        argv += ["--property=" + prop]
    return run([*argv, "--", *command], timeout=timeout)


def sandbox_versions(directory):
    for tool in ("ffmpeg", "ffprobe"):
        output = transient(directory, [directory / "deploy/media-sandbox" / tool, "-version"])
        version = re.search(tool + r" version (?:n)?(\d+)", output)
        require(version and int(version[1]) >= 8, f"{tool} 8+ is required")


def sandbox_smoke(directory):
    sandbox_versions(directory)
    fixtures = sorted((STORAGE / "demo-media").rglob("*"))
    source = next((p for p in fixtures if p.suffix.lower() in (".jpg", ".jpeg") and p.is_file() and not p.is_symlink()), None)
    require(source is not None and source.resolve() == source, "A canonical demo JPEG is required for the parser smoke test")
    transient(directory, [directory / "deploy/media-sandbox/ffprobe", "-v", "error",
                          "-show_format", "-show_streams", "-of", "json", source])
    output = STORAGE / "cache" / ("deployment-smoke-" + secrets.token_hex(8) + ".jpg")
    transient(directory, [directory / "deploy/media-sandbox/ffmpeg", "-nostdin", "-v", "error",
                          "-n", "-threads", "1", "-i", source, "-frames:v", "1", "-threads", "1", output])
    require(output.is_file() and output.stat().st_size > 0, "Sandbox preview generation failed")


def preinitialization_state(state):
    """Fail closed: replacement is not an upgrade/rollback of an initialized app."""
    allowed = {"format", "setup_id", "release", "nginx_baseline", "routing_version",
               "nginx_listeners", "access_sha256", "deployment_config", "staged",
               "staged_history", "staged_replacement"}
    require(set(state) <= allowed and state.get("staged") is True,
            "State has advanced beyond initial staging; replacement requires operator review")
    require(not state.get("staged_replacement") or state["staged_replacement"].get("complete") is True,
            "A replacement was interrupted; inspect state and releases before recovery")
    for path in (PREFIX / "current", UNIT, SITE, ENABLED, BOOTSTRAP):
        require(not path.exists() and not path.is_symlink(), "Activation/service/proxy/bootstrap files exist; staged replacement refused")
    for name in ("state", "cache", "originals", "deploy-snapshots"):
        directory = STORAGE / name
        require(directory.is_dir() and directory.resolve() == directory and not any(directory.iterdir()),
                "Initialization, cache or snapshot files exist; staged replacement refused")
    require(run(["systemctl", "show", SERVICE, "--property=LoadState", "--value"], allowed=(0, 1, 4)) == "not-found",
            "Photos unit/alias already exists")
    require(database_query("SELECT count(*) FROM pg_namespace WHERE nspname='photos';") == "0",
            "Application schema already exists; staged replacement is not a migration")
    free_port(APP_PORT)
    require(tls_prerequisites(state["access_sha256"]) == state["access_sha256"], "Access policy changed")
    effective, fingerprint = nginx_inventory()
    require(fingerprint == state["nginx_baseline"], "Shared nginx configuration changed")
    selected_listeners(state["nginx_listeners"], effective)


def staged_directory(state):
    directory = PREFIX / "releases" / state["release"]
    info = checked_release(directory)
    require(info["id"] == state["release"], "Recorded staged release identity differs")
    immutable_release(directory)
    return directory, info


def require_matching_coordinator(directory):
    require(digest(directory / "scripts/deploy-server.py") == digest(Path(__file__).resolve())
            and digest(directory / "scripts/release.py") == digest(Path(__file__).with_name("release.py")),
            "Release coordinator differs; build/seal the same reviewed source as this command (do not edit an existing sealed release)")


def replace_staged(args, setup):
    state = load_state(setup)
    preinitialization_state(state)
    old, previous = staged_directory(state)
    require(args.release is not None, "--release must point to a newly built and verified Linux release")
    candidate = checked_release(args.release)
    require(candidate["id"] != previous["id"] and candidate["schema_version"] == previous["schema_version"] == 5,
            "Replacement must be a different verified schema-5 Linux release")
    # The future /current management commands must use this corrected profile,
    # not a sealed candidate still containing the old coordinator.
    require_matching_coordinator(args.release)
    destination = PREFIX / "releases" / candidate["id"]
    require(not destination.exists() and not destination.is_symlink(), "Candidate release path exists; it will not be adopted or overwritten")
    # Test the full corrected service profile before committing any replacement.
    # Version-only: no JPEG/cache writes, schema opens or original access.
    sandbox_versions(old)
    receipt = {"from": previous["id"], "to": candidate["id"], "complete": False}
    state["staged_replacement"] = receipt
    save(state)
    release_tool().stage(args.release, PREFIX)
    require(checked_release(destination) == candidate, "New staged release verification failed")
    immutable_release(destination)
    # Keep the old immutable release, including its original manifest/binary.
    state.setdefault("staged_history", []).append(previous["id"])
    state["release"] = candidate["id"]
    receipt["complete"] = True
    save(state)
    print("Incomplete staged release replaced. Previous release retained unchanged; no schema, originals, services or nginx configuration changed.")
    print("Next: install --release <same new build directory> --resume --execute")


def install(args, setup, user):
    listeners = selected_listeners(args.nginx_listen)
    access_fingerprint = tls_prerequisites()
    require(args.release is not None, "install/check requires --release pointing to a built Linux bundle")
    info = checked_release(args.release)
    require_matching_coordinator(args.release)
    require(info["schema_version"] == 5, "This initial installer was reviewed for schema 5 only")
    values = environment()
    require(shutil.disk_usage(STORAGE).free > int(values["PHOTOS_RESERVE_BYTES"]) + 1024**3,
            "Insufficient Photos reserve plus deployment headroom")
    if STATE.exists():
        require(args.resume, "Deployment state exists; inspect it before explicit --resume")
        state = load_state(setup)
        require(not state.get("staged_replacement") or state["staged_replacement"].get("complete") is True,
                "An interrupted replacement requires operator review before installation")
        require(state["release"] == info["id"] and not state.get("installed"), "Only the same incomplete installation may resume")
        require(state["nginx_listeners"] == listeners, "Resume must keep the same nginx socket selection")
        require(state.get("access_sha256") == access_fingerprint, "Private access include changed")
        require(nginx_inventory()[1] == state["nginx_baseline"], "Shared nginx config changed since preflight")
    else:
        require(not args.resume, "No deployment exists to resume")
        fingerprint = initial_checks(listeners)
        state = {"format": "photos-deployment-v1", "setup_id": setup["id"],
                 "release": info["id"], "nginx_baseline": fingerprint,
                 "routing_version": 4, "nginx_listeners": listeners, "access_sha256": access_fingerprint,
                 "deployment_config": current_config()}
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
    snapshots = STORAGE / "deploy-snapshots"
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
    marker = STORAGE / "originals/.photos-library"
    if not marker.exists():
        transient(staged, [staged / "bin/photos", "init-storage"])
    require(marker.is_file() and not marker.is_symlink() and marker.stat().st_uid == user.pw_uid
            and marker.stat().st_size == 0, "Unexpected managed-storage marker")
    transient(staged, [staged / "bin/photos", "doctor"])
    snapshot = snapshots / info["id"]
    if not snapshot.exists():
        transient(staged, [staged / "bin/photos", "backup", snapshot, "--include-originals"], timeout=600)
    # Existing snapshot validity is enforced by the existing guarded activator.
    run(["/usr/bin/python3", "-B", "-I", staged / "scripts/release.py", "activate", info["id"],
         "--prefix", PREFIX, "--state", STORAGE / "state", "--backup", snapshot, "--execute"],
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


def https_ready(listeners=NGINX_SOCKETS):
    # --disable must be first: ignore root's curlrc. No environment proxy,
    # redirects, -k, custom CA bypass, forged forwarding headers or DNS changes.
    base = ["curl", "--disable", "--noproxy", "*", "--silent", "--show-error",
            "--connect-timeout", "5", "--max-time", "15"]
    address = f"[{LAN}]" if ":" in LAN else LAN
    redirect = run([*base, "--proto", "=http", "--resolve", f"{HOST}:80:{address}",
                    "--output", "/dev/null", "--write-out", "%{http_code} %{redirect_url}",
                    f"http://{HOST}/api/v1/ready"])
    require(redirect == f"301 https://{HOST}/api/v1/ready", "Photos HTTP redirect check failed")
    result = run([*base, "--proto", "=https", "--resolve", f"{HOST}:443:{address}",
                  "--fail", "--output", "/dev/null", "--write-out", "%{http_code}",
                  f"https://{HOST}/api/v1/ready"])
    require(result == "200", "Photos verified HTTPS readiness failed")
    for address in ["127.0.0.1", *(["[::1]"] if "[::]:443" in listeners else [])]:
        denied = run([*base, "--proto", "=https", "--resolve", f"{HOST}:443:{address}",
                      "--output", "/dev/null", "--write-out", "%{http_code}",
                      f"https://{HOST}/api/v1/ready"])
        require(denied == "403", "Photos loopback access was not denied by the passed-in private policy")


def wait_ready():
    for attempt in range(20):
        try:
            ready(APP_PORT)
            return
        except (OSError, Refused):
            if attempt == 19:
                raise Refused("Photos readiness failed; inspect/stop photos.service (its configured on-failure restart policy may be active)")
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
        tls_prerequisites(state.get("access_sha256"))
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
        https_ready(listeners)
        print(f"Verified HTTPS nginx site ready for {HOST} -> 127.0.0.1:{APP_PORT} on existing sockets: {', '.join(listeners)}")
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
        print("Stopped only photos.service. Database, files, nginx and other apps retained.")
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
        print("Enabled only photos.service at boot.")


def main():
    global DIAGNOSTICS
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["plan", "inspect-nginx", "check", "install", "start", "finish-bootstrap", "enable-boot",
                                          "enable-proxy", "disable-proxy", "stop", "sandbox-check", "replace-staged"], nargs="?", default="plan")
    parser.add_argument("--release", type=Path)
    parser.add_argument("--config", type=Path, help="Private JSON file with the six deployment settings (or pass flags below)")
    parser.add_argument("--hostname")
    parser.add_argument("--probe-address", help="Concrete server IP reachable from its own LAN/private route")
    parser.add_argument("--allow-cidr", action="append", dest="allowed_cidrs")
    parser.add_argument("--access-include")
    parser.add_argument("--tls-certificate")
    parser.add_argument("--tls-key")
    parser.add_argument("--nginx-listen", action="append",
                        help="Existing 80/443 socket; defaults to the reviewed IPv4+IPv6 HTTP/HTTPS sockets")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--confirm-private-ingress", action="store_true")
    args = parser.parse_args()
    settings = {"hostname": args.hostname, "probe_address": args.probe_address,
                "allowed_cidrs": args.allowed_cidrs, "access_include": args.access_include,
                "tls_certificate": args.tls_certificate, "tls_key": args.tls_key}
    supplied = any(value is not None for value in settings.values())
    require(not (args.config and supplied), "Use either --config or individual deployment flags, not both")
    if args.config:
        info = args.config.lstat()
        require(stat.S_ISREG(info.st_mode) and not info.st_mode & 0o077, "Configuration file must be private (mode 600), regular and not a symlink")
        def unique(pairs):
            result = {}
            for key, value in pairs:
                require(key not in result, "Duplicate JSON configuration key")
                result[key] = value
            return result
        apply_config(json.loads(args.config.read_text(), object_pairs_hook=unique))
    elif supplied:
        apply_config(settings)
    listeners_supplied = args.nginx_listen is not None
    if args.nginx_listen is None:
        args.nginx_listen = list(NGINX_SOCKETS)
    print(f"Photos: existing nginx HTTPS -> {HOST or '<hostname required>'} -> Rust 127.0.0.1:{APP_PORT}; HTTP redirects to HTTPS")
    print("start will enable only photos.service at boot after readiness passes.")
    print(f"Only {PREFIX}, {UNIT}, {SITE}, {ENABLED}, {STATE}, and Photos bootstrap/runtime/snapshot files are in scope.")
    print("Configured access include and TLS certificate are read-only. No package installs/upgrades, shared nginx edits, tunnel edits, PostgreSQL administration, /mnt/Media access or real-library indexing.")
    if args.action == "plan" or (args.action not in ("check", "inspect-nginx") and not args.execute):
        print("PLAN ONLY. See docs/server-deployment.md for build, checks and separate activation steps.")
        return
    if args.action == "inspect-nginx":
        require(CONFIG is not None, "Pass --config or all six deployment settings for first inspection")
        require(platform.system() == "Linux" and os.geteuid() == 0, "Inspect on the Ubuntu host with sudo")
        effective, fingerprint = nginx_inventory()
        print("Existing simple HTTP sockets (select those used by your tunnel's nginx origin):")
        for value in existing_http_listeners(effective):
            print("  --nginx-listen " + value)
        print("Existing simple HTTPS sockets:")
        for value in existing_https_listeners(effective):
            print("  --nginx-listen " + value + " (ssl)")
        tls_prerequisites()
        print("Effective configuration SHA-256: " + fingerprint)
        print("Configured certificate and private access checked. Complex listener options require manual review. No files/services changed.")
        return
    setup, user = prerequisites(runtime=args.action not in ("stop", "disable-proxy"))
    if args.action in ("check", "install"):
        if args.resume:
            saved = load_state(setup)
            if not listeners_supplied:
                args.nginx_listen = saved["nginx_listeners"]
        require(CONFIG is not None, "Pass --config or all six deployment settings for initial check/install")
    if args.action == "check":
        require(args.release is not None, "--release is required")
        checked_release(args.release)
        initial_checks(selected_listeners(args.nginx_listen))
        print("Read-only preflight passed. Sandboxes still need execution under service restrictions during install.")
        return
    require(sys.stdin.isatty(), "Interactive confirmation required")
    phrase = "PHOTOS " + args.action.upper()
    require(input(f"Type {phrase} to continue: ").strip() == phrase, "Cancelled")
    DIAGNOSTICS = True
    os.umask(0o022)
    fd = os.open(STORAGE / "deployment.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action == "install":
            install(args, setup, user)
        elif args.action == "replace-staged":
            require(not args.resume, "replace-staged and --resume are separate operations")
            replace_staged(args, setup)
        elif args.action == "sandbox-check":
            state = load_state(setup)
            directory, _ = staged_directory(state)
            sandbox_versions(directory)
            print("Both parser version commands passed under the full Photos profile. No release/state/config was replaced; media smoke tests remain part of install.")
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
