#!/usr/bin/env python3
"""Privileged Ubuntu pilot preparation. Invoked by setup-server-pilot.py.

Never run automatically on the development Mac. No nginx, tunnel, Photos
service, real-media adoption, broad upgrades, cluster deletion or password resets.
"""
import argparse
import base64
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path, PurePosixPath
import pwd
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tarfile
import time

PACKAGES = ("postgresql-18", "postgresql-client-18", "postgresql-18-pgvector")
VERSION = "18"
CLUSTER = "photos_pilot"
DATABASE = "photos_pilot"
ROLE = "photos_pilot"
PORT = 55432
PILOT = Path("/var/lib/photos-pilot")
ENV_FILE = Path("/etc/photos-pilot.env")
CLUSTER_CONFIG = Path("/etc/postgresql/18/photos_pilot")
PG_BIN = Path("/usr/lib/postgresql/18/bin")
MARKER = "photos-pilot-setup:"
# GECOS comments cannot contain ':' (the /etc/passwd field delimiter).
# Keep the database/env marker unchanged for existing setup state.
ACCOUNT_MARKER = "photos-pilot-setup-"


class Refused(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Refused(message)


def sha256(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def relative(name):
    path = PurePosixPath(name)
    require(name and path.parts and not path.is_absolute() and all(p not in (".", "..") for p in path.parts)
            and str(path) == name, "Unsafe bundle path")
    return path


def inspect_bundle(bundle, expected):
    require(sha256(bundle) == expected, "Uploaded bundle checksum differs")
    with tarfile.open(bundle, "r") as archive:
        members = archive.getmembers()
        names = [m.name for m in members]
        require(len(names) == len(set(names)) and all(m.isfile() for m in members),
                "Bundle must contain only unique regular files")
        require("manifest.json" in names and "install-pilot.py" in names, "Incomplete bundle")
        member = archive.getmember("manifest.json")
        require(member.size <= 1024 * 1024, "Manifest too large")
        manifest_bytes = archive.extractfile(member).read()
        manifest = json.loads(manifest_bytes)
        require(manifest.get("format") == "photos-pilot-fixtures-v1", "Unsupported fixture format")
        files = manifest["files"]
        require(isinstance(files, list) and len(files) == 37, "Expected exactly the 37 private demo fixtures")
        expected_names = {"manifest.json", "install-pilot.py"}
        total = 0
        for file in files:
            relative(file["path"])
            require(re.fullmatch("[a-f0-9]{64}", file["sha256"]) is not None, "Invalid file checksum")
            require(isinstance(file["size"], int) and 0 < file["size"] <= 256 * 1024**2, "Invalid file size")
            name = "media/" + file["path"]
            require(name not in expected_names, "Duplicate fixture path")
            expected_names.add(name)
            require(name in names and archive.getmember(name).size == file["size"], "Incomplete fixture")
            with archive.extractfile(name) as stream:
                require(hashlib.file_digest(stream, "sha256").hexdigest() == file["sha256"], "Fixture checksum differs")
            total += file["size"]
        require(total <= 1024**3 and total == manifest["bytes"], "Unexpected fixture total")
        require(set(names) == expected_names, "Unexpected files in setup bundle")
    return manifest, hashlib.sha256(manifest_bytes).hexdigest()


def run(argv, *, input=None, timeout=120, env=None, quiet=False):
    result = subprocess.run(argv, input=input, text=True, capture_output=True, timeout=timeout,
                            env=env or {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C",
                                        "DEBIAN_FRONTEND": "noninteractive"})
    if not quiet:
        # Only normal package/cluster output, never SQL/password input.
        if result.stdout:
            print(result.stdout, end="", flush=True)
        if result.stderr:
            print(result.stderr, end="", file=sys.stderr, flush=True)
    require(result.returncode == 0, "A required setup command failed; review the terminal output and saved setup state")
    return result.stdout.strip()


def checked_ext4(path):
    """Do not create a missing mount as a substitute for ext4."""
    ancestor = Path(path)
    while not ancestor.exists():
        require(not ancestor.is_symlink(), "Symlinked destination refused")
        ancestor = ancestor.parent
    require(ancestor.resolve() == ancestor and ancestor.is_dir(), "Use canonical existing destination parents")
    filesystem = run(["findmnt", "-rn", "-T", str(ancestor), "-o", "FSTYPE"], quiet=True)
    require(filesystem == "ext4", "Pilot and PostgreSQL storage must be ext4; /mnt/Media is not used")
    return ancestor


def new_private(path, content, mode=0o600):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "w") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    sync_dir(path.parent)


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def private_root_file(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o077,
            "Setup state/credential files must be root-owned private regular files")


def save_state(state):
    temporary = PILOT / (".setup-state-" + secrets.token_hex(8))
    new_private(temporary, json.dumps(state, indent=2) + "\n")
    temporary.replace(PILOT / "setup-state.json")
    sync_dir(PILOT)


def apt_plan_has_changes(text):
    # Installing NEW dependencies is allowed; upgrading/removing ANY existing
    # package is not. No --fix-broken, autoremove, dist-upgrade or new repository.
    return any(line.startswith(("Remv ", "Purg "))
               or re.match(r"^Inst \S+ \[", line) for line in text.splitlines())


def install_packages():
    print("Refreshing configured Ubuntu package indexes; no repositories will be added.", flush=True)
    run(["apt-get", "update", "-o", "APT::Update::Error-Mode=any",
         "-o", "Acquire::Retries=1", "-o", "Acquire::http::Timeout=30"], timeout=600)
    specifications = []
    for package in PACKAGES:
        installed = subprocess.run(["dpkg-query", "-W", "-f=${db:Status-Status}\t${Version}", package],
                                   text=True, capture_output=True)
        fields = installed.stdout.split("\t")
        if installed.returncode == 0 and len(fields) == 2 and fields[0] == "installed":
            version = fields[1]
        else:
            policy = run(["apt-cache", "policy", package], quiet=True)
            candidate = re.search(r"^\s*Candidate:\s*(\S+)", policy, re.M)
            require(candidate is not None and candidate[1] != "(none)",
                    "Required PostgreSQL 18/pgvector package not available in configured repositories; nothing will be force-installed")
            version = candidate[1]
        specifications.append(package + "=" + version)
    args = ["apt-get", "-o", "DPkg::Lock::Timeout=60", "--no-install-recommends", "--no-remove", "install", *specifications]
    plan = run([*args[:1], "-s", *args[1:]], timeout=120)
    require(not apt_plan_has_changes(plan), "Installation would upgrade/remove existing packages; refused. Review that dependency plan manually")
    run([*args[:1], "-y", *args[1:]], timeout=1200)
    for package in PACKAGES:
        run(["dpkg-query", "-W", "-f=${binary:Package} ${Version}\n", package])


def cluster_rows(output):
    return [line.split()[:6] for line in output.splitlines() if line.strip()]


CLUSTER_SETTINGS = {
    "listen_addresses": "'127.0.0.1'", "shared_buffers": "'128MB'",
    "work_mem": "'4MB'", "max_connections": "20",
    "password_encryption": "'scram-sha-256'", "log_statement": "'none'",
}


def write_cluster_config(path):
    # pg_conftool's numeric heuristic mistakes IPv4 for a float; prequoting
    # its input would instead double-escape the quotes. Write only our six
    # fixed settings directly as PostgreSQL config syntax.
    require(path.is_file() and not path.is_symlink() and path.resolve() == path,
            "Pilot config must be a canonical regular file")
    info = path.stat()
    lines = []
    for line in path.read_text().splitlines(keepends=True):
        if line.rstrip("\r\n") == "# Photos pilot bootstrap settings":
            continue
        if any(re.match(r"^\s*" + key + r"(?:\s*=|\s+)", line) for key in CLUSTER_SETTINGS):
            continue
        lines.append(line)
    text = "".join(lines).rstrip("\n") + "\n"
    text += "# Photos pilot bootstrap settings\n"
    text += "".join(f"{key} = {value}\n" for key, value in CLUSTER_SETTINGS.items())
    temporary = path.with_name(".photos-pilot-config-" + secrets.token_hex(8))
    new_private(temporary, text)
    os.chown(temporary, info.st_uid, info.st_gid)
    temporary.chmod(stat.S_IMODE(info.st_mode))
    temporary.replace(path)
    sync_dir(path.parent)


def create_cluster(state):
    rows = cluster_rows(run(["pg_lsclusters", "--no-header"], quiet=True))
    ours = [row for row in rows if row[:2] == [VERSION, CLUSTER]]
    require(not any(row[2] == str(PORT) and row[:2] != [VERSION, CLUSTER] for row in rows),
            "Pilot PostgreSQL port is assigned to another cluster")
    marker = CLUSTER_CONFIG / "photos-pilot-setup-id"
    if ours:
        require(marker.is_file() and not marker.is_symlink(), "Existing pilot cluster is unmarked")
        private_root_file(marker)
        require(marker.read_text().strip() == state["id"],
                "Existing pilot cluster has no matching ownership marker; it will not be adopted or modified")
        require(ours[0][2] == str(PORT), "Pilot cluster port changed; review manually")
    else:
        require(not CLUSTER_CONFIG.exists() and not Path("/var/lib/postgresql/18/photos_pilot").exists(),
                "Existing cluster directories will not be overwritten")
        checked_ext4(Path("/var/lib/postgresql"))
        run(["pg_createcluster", VERSION, CLUSTER, "--port", str(PORT), "--start-conf=auto",
             "--datadir", "/var/lib/postgresql/18/photos_pilot", "--socketdir", "/var/run/postgresql",
             "--", "--auth-local=peer", "--auth-host=scram-sha-256",
             "--locale=C", "--encoding=UTF8"], timeout=180)
        new_private(marker, state["id"] + "\n")
    rows = cluster_rows(run(["pg_lsclusters", "--no-header"], quiet=True))
    ours = next(row for row in rows if row[:2] == [VERSION, CLUSTER])
    require(len(ours) == 6 and ours[4] == "postgres" and ours[5] == "/var/lib/postgresql/18/photos_pilot",
            "Pilot cluster owner/data directory changed; review manually")
    checked_ext4(Path(ours[5]))
    # Only this newly-created, marked pilot cluster is configured or started.
    write_cluster_config(CLUSTER_CONFIG / "postgresql.conf")
    # Parse the entire config without starting a server; catch syntax errors
    # before handing control to systemd.
    require(run(["runuser", "-u", "postgres", "--", str(PG_BIN / "postgres"),
                 "-D", ours[5], "-c", "config_file=" + str(CLUSTER_CONFIG / "postgresql.conf"),
                 "-C", "listen_addresses"], quiet=True) == "127.0.0.1",
            "Pilot configuration parse/loopback check failed")
    rows = cluster_rows(run(["pg_lsclusters", "--no-header"], quiet=True))
    ours = next(row for row in rows if row[:2] == [VERSION, CLUSTER])
    if ours[3].split(",")[0] != "online":
        run(["pg_ctlcluster", VERSION, CLUSTER, "start"], timeout=120)
    # A resumed online cluster is reloaded, never restarted along with other DBs.
    run(["pg_ctlcluster", VERSION, CLUSTER, "reload"], timeout=30)
    state["cluster_ready"] = True
    save_state(state)


def psql(sql, database="postgres"):
    return run(["runuser", "-u", "postgres", "--", str(PG_BIN / "psql"), "-X", "-w",
                "-v", "ON_ERROR_STOP=1", "-A", "-t", "-h", "/var/run/postgresql",
                "-p", str(PORT), "-d", database], input=sql, quiet=True, timeout=30)


def scram_verifier(password):
    salt = secrets.token_bytes(16)
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 4096)
    client = hmac.digest(salted, b"Client Key", "sha256")
    stored = hashlib.sha256(client).digest()
    server = hmac.digest(salted, b"Server Key", "sha256")
    b64 = lambda value: base64.b64encode(value).decode("ascii")
    return "SCRAM-SHA-256$4096:" + b64(salt) + "$" + b64(stored) + ":" + b64(server)


def configure_database(state):
    marker = MARKER + state["id"]
    require(re.fullmatch("[a-f0-9]{24}", state["id"]) is not None, "Invalid setup identifier")
    if ENV_FILE.exists() or ENV_FILE.is_symlink():
        private_root_file(ENV_FILE)
        lines = ENV_FILE.read_text().splitlines()
        require(lines and lines[0] == "# " + marker, "Existing pilot environment file will not be overwritten")
        match = re.search(r"^PHOTOS_DATABASE_URL=postgresql://photos_pilot:([A-Za-z0-9_-]+)@127\.0\.0\.1:55432/photos_pilot\?sslmode=disable$", "\n".join(lines), re.M)
        require(match is not None, "Pilot database configuration changed; review manually")
        password = match[1]
    else:
        password = secrets.token_urlsafe(32)
        content = (f"# {marker}\n"
                   f"PHOTOS_DATABASE_URL=postgresql://{ROLE}:{password}@127.0.0.1:{PORT}/{DATABASE}?sslmode=disable\n"
                   "PHOTOS_DATABASE_SCHEMA=photos\n"
                   f"PHOTOS_PG_BIN={PG_BIN}\n"
                   f"PHOTOS_DATA={PILOT}/state\nPHOTOS_CACHE={PILOT}/cache\n"
                   f"PHOTOS_ORIGINALS={PILOT}/originals\nPHOTOS_INGEST_ROOTS={PILOT}/demo-media\n"
                   f"PHOTOS_REQUIRE_MARKER=true\nPHOTOS_RESERVE_BYTES={state['reserve_bytes']}\n"
                   "PHOTOS_CACHE_LIMIT_BYTES=10737418240\n")
        new_private(ENV_FILE, content)
    role = psql(f"SELECT rolname||'|'||rolsuper::text||'|'||rolcreatedb::text||'|'||rolcreaterole::text||'|'||rolreplication::text||'|'||rolbypassrls::text||'|'||rolcanlogin::text||'|'||COALESCE(shobj_description(oid,'pg_authid'),'') FROM pg_roles WHERE rolname='{ROLE}';")
    if role:
        require(role == f"{ROLE}|false|false|false|false|false|true|{marker}",
                "Existing role/permissions do not match this setup; no password or privileges will be reset")
    else:
        verifier = scram_verifier(password)
        psql(f"BEGIN; CREATE ROLE {ROLE} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD '{verifier}'; COMMENT ON ROLE {ROLE} IS '{marker}'; COMMIT;")
    database = psql(f"SELECT pg_get_userbyid(datdba)||'|'||pg_encoding_to_char(encoding)||'|'||COALESCE(shobj_description(oid,'pg_database'),'') FROM pg_database WHERE datname='{DATABASE}';")
    if database:
        require(database == f"{ROLE}|UTF8|{marker}",
                "Existing pilot database ownership/marker/UTF8 encoding differs; it will not be adopted or recreated")
    else:
        # Older bootstrap versions initialized SQL_ASCII templates. Do not
        # destroy/reinitialize that cluster: template0 supports explicit UTF8.
        psql(f"CREATE DATABASE {DATABASE} OWNER {ROLE} TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C';")
        psql(f"COMMENT ON DATABASE {DATABASE} IS '{marker}';")
    require(psql("SHOW server_encoding;", DATABASE) == "UTF8", "Pilot database must use UTF8")
    # The restricted app role cannot install privileged extensions itself.
    psql("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;", DATABASE)
    require(psql("SELECT count(*) FROM pg_extension e JOIN pg_namespace n ON n.oid=e.extnamespace WHERE e.extname='vector' AND n.nspname='public';", DATABASE) == "1",
            "pgvector verification failed")
    require(psql("SELECT '[1,0]'::public.vector <=> '[1,0]'::public.vector;", DATABASE) == "0",
            "pgvector cosine-distance smoke test failed")
    require(psql("SHOW listen_addresses;") == "127.0.0.1", "Pilot database is not loopback-only")
    env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "PGPASSWORD": password,
           "PGCONNECT_TIMEOUT": "5", "PGSSLMODE": "disable"}
    require(run([str(PG_BIN / "psql"), "-X", "-w", "-A", "-t", "-h", "127.0.0.1",
                 "-p", str(PORT), "-U", ROLE, "-d", DATABASE, "-c", "SELECT 1;"],
                env=env, quiet=True) == "1", "Pilot credential verification failed; no password was changed on an existing role")
    state["database_ready"] = True
    save_state(state)


def account(state):
    try:
        user = pwd.getpwnam("photos")
        require(user.pw_uid != 0 and user.pw_gecos == ACCOUNT_MARKER + state["id"]
                and user.pw_shell in ("/usr/sbin/nologin", "/sbin/nologin"),
                "Existing photos account will not be adopted or modified")
    except KeyError:
        run(["useradd", "--system", "--user-group", "--no-create-home", "--home-dir", str(PILOT),
             "--shell", "/usr/sbin/nologin", "--comment", ACCOUNT_MARKER + state["id"], "photos"])
        user = pwd.getpwnam("photos")
    os.chown(PILOT, 0, user.pw_gid)
    PILOT.chmod(0o750)
    return user


def copy_media(bundle, manifest, state, user, reserve):
    destination = PILOT / "demo-media"
    pending = PILOT / (".demo-media-" + state["id"])
    require(not destination.is_symlink() and not pending.is_symlink(), "Symlinked media roots refused")
    if destination.exists():
        require(state.get("media_complete"), "Unmarked existing demo-media directory refused")
        verify_media(destination, manifest, user)
        return
    if pending.exists():
        info = pending.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o077,
                "Unexpected partial media directory; review manually")
    else:
        pending.mkdir(mode=0o700)
    with tarfile.open(bundle, "r") as archive:
        for file in manifest["files"]:
            target = pending / file["path"]
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            require(target.parent.resolve() == target.parent and not target.is_symlink(), "Symlinked media destination refused")
            if target.exists():
                require(sha256(target) == file["sha256"], "Existing fixture differs; no overwrite performed")
                continue
            require(shutil.disk_usage(PILOT).free > reserve + file["size"], "Free-space reserve reached")
            temporary = target.with_name(target.name + ".partial-" + state["id"])
            # Only an owned partial, beneath a private root-owned staging dir,
            # may be replaced on explicit --resume. Final files are never replaced.
            if temporary.exists():
                require(not temporary.is_symlink() and temporary.lstat().st_uid == 0, "Unexpected partial file refused")
                temporary.unlink()
            with archive.extractfile("media/" + file["path"]) as source, temporary.open("xb") as output:
                shutil.copyfileobj(source, output, length=1024 * 1024)
                output.flush()
                os.fsync(output.fileno())
            require(sha256(temporary) == file["sha256"], "Copied fixture checksum failed")
            temporary.rename(target)
            sync_dir(target.parent)
    verify_media(pending, manifest)
    # Commit ownership only after all files verify. Interrupted ownership/rename
    # phases deliberately require operator review rather than adopting an unknown tree.
    for file in manifest["files"]:
        path = pending / file["path"]
        os.chown(path, user.pw_uid, user.pw_gid)
        path.chmod(0o600)
    for directory in sorted((p for p in pending.rglob("*") if p.is_dir()), reverse=True):
        os.chown(directory, user.pw_uid, user.pw_gid)
        directory.chmod(0o700)
    os.chown(pending, user.pw_uid, user.pw_gid)
    pending.chmod(0o700)
    pending.rename(destination)
    sync_dir(PILOT)
    state["media_complete"] = True
    save_state(state)
    verify_media(destination, manifest, user)


def verify_media(root, manifest, user=None):
    require(root.is_dir() and not root.is_symlink(), "Unexpected fixture root")
    expected = {file["path"] for file in manifest["files"]}
    actual = set()
    for path in root.rglob("*"):
        require(not path.is_symlink(), "Fixture symlinks refused")
        if path.is_file():
            actual.add(path.relative_to(root).as_posix())
        else:
            require(path.is_dir(), "Special file refused")
    require(actual == expected, "Fixture inventory differs")
    for file in manifest["files"]:
        path = root / file["path"]
        require(path.stat().st_size == file["size"] and sha256(path) == file["sha256"],
                "Fixture bytes differ")
        if user:
            require(path.stat().st_uid == user.pw_uid, "Fixture ownership differs")


def execute(bundle, expected, resume, reserve_gib):
    require(sys.platform == "linux" and os.geteuid() == 0, "Run on Ubuntu via explicit sudo, not on the Mac")
    require('ID=ubuntu' in Path("/etc/os-release").read_text().splitlines(), "This installer supports Ubuntu Server only")
    manifest, manifest_hash = inspect_bundle(bundle, expected)
    ancestor = checked_ext4(PILOT)
    checked_ext4(Path("/var/lib/postgresql"))
    reserve = reserve_gib * 1024**3
    require(shutil.disk_usage(ancestor).free > reserve + manifest["bytes"] * 2 + 3 * 1024**3,
            "Insufficient ext4 space for pilot, packages and reserve")
    state_path = PILOT / "setup-state.json"
    if PILOT.exists():
        require(resume and PILOT.resolve() == PILOT and state_path.is_file(),
                "Pilot directory already exists; only a marked explicit --resume is permitted")
        require(PILOT.stat().st_uid == 0 and not PILOT.stat().st_mode & 0o022,
                "Pilot setup directory must be root-owned and not group/world writable")
        private_root_file(state_path)
        state = json.loads(state_path.read_text())
        require(state.get("format") == "photos-pilot-setup-v1" and state.get("manifest_sha256") == manifest_hash,
                "Existing setup does not match these fixtures")
        require(re.fullmatch("[a-f0-9]{24}", state.get("id", "")) is not None, "Invalid saved setup state")
        require(not state.get("completed_at"), "Setup is already complete; do not reuse bootstrap to change a deployed installation")
    else:
        require(not resume and not ENV_FILE.exists() and not ENV_FILE.is_symlink(), "Unexpected existing pilot configuration")
        try:
            pwd.getpwnam("photos")
        except KeyError:
            pass
        else:
            raise Refused("The photos account already exists; no account will be adopted")
        require(not CLUSTER_CONFIG.exists() and not Path("/var/lib/postgresql/18/photos_pilot").exists(),
                "Pilot cluster path already exists")
        PILOT.mkdir(mode=0o700)
        state = {"format": "photos-pilot-setup-v1", "id": secrets.token_hex(12), "reserve_bytes": reserve,
                 "manifest_sha256": manifest_hash, "started_at": int(time.time())}
        save_state(state)
    fd = os.open(PILOT / "setup.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Re-read after locking: another setup may have finished since preflight.
        private_root_file(state_path)
        state = json.loads(state_path.read_text())
        require(not state.get("completed_at") and state.get("manifest_sha256") == manifest_hash,
                "Setup state changed or is complete; review manually")
        require(state.get("reserve_bytes") == reserve, "Resume must keep the original free-space reserve")
        user = account(state)
        copy_media(bundle, manifest, state, user, reserve)
        if not state.get("packages_ready"):
            install_packages()
            state["packages_ready"] = True
            save_state(state)
        create_cluster(state)
        configure_database(state)
        for name in ("state", "cache", "originals"):
            directory = PILOT / name
            if not directory.exists():
                directory.mkdir(mode=0o700)
                os.chown(directory, user.pw_uid, user.pw_gid)
            require(directory.is_dir() and not directory.is_symlink() and directory.stat().st_uid == user.pw_uid,
                    "Existing pilot runtime directory has unexpected ownership")
        # The real managed-storage marker is intentionally created by the Photos
        # CLI during the later application deployment, not by this installer.
        state["completed_at"] = int(time.time())
        save_state(state)
        summary = {"complete": True, "demo_files": len(manifest["files"]), "demo_bytes": manifest["bytes"],
                   "demo_directory": str(PILOT / "demo-media"), "database": DATABASE, "role": ROLE,
                   "cluster": VERSION + "/" + CLUSTER, "host": "127.0.0.1", "port": PORT,
                   "credentials_file": str(ENV_FILE), "photos_service_installed": False,
                   "nginx_or_tunnel_changed": False, "real_media_changed": False}
        summary["other_clusters_untouched"] = [row[:4] for row in cluster_rows(run(["pg_lsclusters", "--no-header"], quiet=True))
                                               if row[:2] != [VERSION, CLUSTER]]
        print("PHOTOS_PILOT_RESULT " + json.dumps(summary), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--reserve-gib", type=int, default=50)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    require(args.execute, "Explicit --execute required; review the local plan first")
    require(1 <= args.reserve_gib <= 1024, "Invalid free-space reserve")
    execute(args.bundle.resolve(), args.sha256, args.resume, args.reserve_gib)


if __name__ == "__main__":
    try:
        main()
    except (Refused, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        message = str(error) if isinstance(error, Refused) else type(error).__name__
        print("Pilot setup stopped safely: " + message, file=sys.stderr)
        print("No automatic rollback/deletion was attempted. Inspect the private setup state; use --resume only for a matching marked setup. Interrupted cluster/database creation may require manual review.", file=sys.stderr)
        sys.exit(1)
