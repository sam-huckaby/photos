#!/usr/bin/env python3
"""One-time, pre-application transition from the historical pilot bootstrap.

Plan/check by default. Never deploys Photos, edits nginx/tunnels, changes
postgresql/main, resets credentials, drops a database or deletes media.
Interrupted execution requires operator review, not an automatic retry.
"""
import argparse
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
import tarfile
import time

OLD = Path("/var/lib/photos-pilot")
NEW = Path("/var/lib/photos")
OLD_ENV = Path("/etc/photos-pilot.env")
NEW_ENV = Path("/etc/photos.env")
OLD_CONFIG = Path("/etc/postgresql/18/photos_pilot")
NEW_CONFIG = Path("/etc/postgresql/18/photos")
JOURNAL = Path("/var/lib/photos-layout-migration.json")
PG = Path("/usr/lib/postgresql/18/bin")
spec = importlib.util.spec_from_file_location("photos_setup", Path(__file__).with_name("server-install.py"))
ops = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ops)
require = ops.require
Refused = ops.Refused


def read_environment(path, setup_id):
    ops.private_root_file(path)
    text = path.read_text()
    require(text.splitlines()[0] == "# photos-pilot-setup:" + setup_id, "Legacy environment ownership marker differs")
    values = {}
    for line in text.splitlines()[1:]:
        if not line:
            continue
        key, value = line.split("=", 1)
        require(key not in values, "Duplicate environment setting")
        values[key] = value
    expected = {
        "PHOTOS_DATABASE_SCHEMA": "photos", "PHOTOS_PG_BIN": str(PG),
        "PHOTOS_DATA": str(OLD / "state"), "PHOTOS_CACHE": str(OLD / "cache"),
        "PHOTOS_ORIGINALS": str(OLD / "originals"), "PHOTOS_INGEST_ROOTS": str(OLD / "demo-media"),
        "PHOTOS_REQUIRE_MARKER": "true",
    }
    require(all(values.get(key) == value for key, value in expected.items()), "Unexpected legacy paths/schema")
    require(set(values) == set(expected) | {"PHOTOS_DATABASE_URL", "PHOTOS_RESERVE_BYTES", "PHOTOS_CACHE_LIMIT_BYTES"},
            "Unexpected legacy environment keys")
    match = re.fullmatch(r"postgresql://photos_pilot:([A-Za-z0-9_-]+)@127\.0\.0\.1:55432/photos_pilot\?sslmode=disable",
                         values["PHOTOS_DATABASE_URL"])
    require(match is not None, "Unexpected legacy database URL")
    require(all(values[key].isdigit() and int(values[key]) > 0
                for key in ("PHOTOS_RESERVE_BYTES", "PHOTOS_CACHE_LIMIT_BYTES")), "Invalid storage limits")
    return text, values


def manifest_from_bundle(bundle, expected_hash):
    """Authenticate the original fixture inventory against root-owned setup state."""
    with tarfile.open(bundle, "r") as archive:
        members = archive.getmembers()
        require(len({m.name for m in members}) == len(members) and all(m.isfile() for m in members),
                "Legacy bundle must contain unique regular files only")
        member = archive.getmember("manifest.json")
        require(member.size <= 1024**2, "Fixture inventory is too large")
        data = archive.extractfile(member).read()
        require(hashlib.sha256(data).hexdigest() == expected_hash, "Bundle inventory does not match completed bootstrap")
        manifest = json.loads(data)
        require(manifest.get("format") == "photos-pilot-fixtures-v1" and len(manifest["files"]) == 37,
                "Not the original demo fixture inventory")
        for file in manifest["files"]:
            ops.relative(file["path"])
            require(re.fullmatch("[a-f0-9]{64}", file["sha256"]) and isinstance(file["size"], int)
                    and file["size"] > 0, "Invalid original fixture inventory")
        require(len({file["path"] for file in manifest["files"]}) == 37
                and sum(file["size"] for file in manifest["files"]) == manifest["bytes"],
                "Fixture inventory totals/paths differ")
        return manifest


def sql(statement, database="postgres"):
    return ops.psql(statement, database)


def rename_database_and_role(setup_id):
    require(re.fullmatch("[a-f0-9]{24}", setup_id), "Invalid setup identity")
    marker = "photos-setup:" + setup_id
    sql(f"BEGIN; ALTER DATABASE photos_pilot RENAME TO photos; ALTER ROLE photos_pilot RENAME TO photos; COMMENT ON DATABASE photos IS '{marker}'; COMMENT ON ROLE photos IS '{marker}'; COMMIT;")


def target_paths():
    return [NEW, NEW_ENV, NEW_CONFIG, Path("/var/lib/postgresql/18/photos"),
            Path("/var/log/postgresql/postgresql-18-photos.log"),
            Path("/run/postgresql/18-photos.pid"),
            Path("/etc/systemd/system/postgresql@18-photos.service"),
            Path("/etc/systemd/system/postgresql@18-photos.service.d"),
            Path("/run/systemd/system/postgresql@18-photos.service"),
            Path("/run/systemd/system/postgresql@18-photos.service.d"),
            Path("/opt/photos"), Path("/etc/systemd/system/photos.service"),
            Path("/etc/nginx/sites-available/photos.conf"), Path("/etc/nginx/sites-enabled/zz-photos.conf"),
            Path("/etc/photos-bootstrap.env")]


def legacy_application_paths():
    return [Path("/opt/photos-pilot"), Path("/etc/systemd/system/photos-pilot.service"),
            Path("/etc/nginx/sites-available/photos-pilot.conf"),
            Path("/etc/nginx/sites-enabled/photos-pilot.conf"),
            Path("/etc/nginx/sites-enabled/zz-photos-pilot.conf"),
            Path("/etc/photos-pilot-bootstrap.env")]


def preflight(bundle):
    require(sys.platform == "linux" and os.geteuid() == 0, "Run read-only check on Ubuntu with sudo")
    require(JOURNAL.parent.resolve() == JOURNAL.parent and JOURNAL.parent.stat().st_uid == 0
            and not JOURNAL.parent.stat().st_mode & 0o022, "Migration journal parent must be canonical and root-owned")
    require(not JOURNAL.exists() and not JOURNAL.is_symlink(), "Migration journal already exists; inspect it before any recovery")
    for path in target_paths():
        require(not path.exists() and not path.is_symlink(), f"Stable-name collision; nothing will be overwritten: {path}")
    for path in legacy_application_paths():
        require(not path.exists() and not path.is_symlink(), "Application deployment has begun; this bootstrap-only transition is refused")
    for unit in ("photos.service", "photos-pilot.service"):
        result = subprocess.run(["systemctl", "show", unit, "--property=LoadState", "--value"],
                                capture_output=True, text=True, timeout=15)
        require(result.returncode in (0, 1, 4) and result.stdout.strip() == "not-found",
                "Existing application unit/alias must not be adopted")
    for prop, expected in (("FragmentPath", ("/usr/lib/systemd/system/postgresql@.service", "/lib/systemd/system/postgresql@.service")),
                           ("DropInPaths", ("",))):
        result = subprocess.run(["systemctl", "show", "postgresql@18-photos.service", "--property=" + prop, "--value"],
                                capture_output=True, text=True, timeout=15)
        require(result.returncode == 0 and result.stdout.strip() in expected, "Unexpected target PostgreSQL unit override/drop-in")
    ops.checked_ext4(OLD)
    ops.checked_ext4(NEW)
    require(OLD.is_dir() and OLD.resolve() == OLD and OLD.stat().st_uid == 0
            and not OLD.stat().st_mode & 0o022 and OLD.stat().st_dev == NEW.parent.stat().st_dev,
            "Legacy root must be root-owned and on the same ext4 filesystem as its new name")
    state_path = OLD / "setup-state.json"
    ops.private_root_file(state_path)
    setup = json.loads(state_path.read_text())
    require(setup.get("format") == "photos-pilot-setup-v1" and setup.get("completed_at")
            and setup.get("database_ready") and setup.get("media_complete")
            and re.fullmatch("[a-f0-9]{24}", setup.get("id", "")), "Completed historical bootstrap required")
    require({p.name for p in OLD.iterdir()} <= {"setup-state.json", "setup.lock", "demo-media", "state", "cache", "originals"},
            "Unexpected legacy files/deployment state; review rather than adopt")
    user = pwd.getpwnam("photos")
    require(user.pw_uid != 0 and user.pw_gecos == "photos-pilot-setup-" + setup["id"]
            and user.pw_dir == str(OLD) and user.pw_shell in ("/usr/sbin/nologin", "/sbin/nologin"), "Photos account ownership differs")
    processes = subprocess.run(["pgrep", "-u", str(user.pw_uid)], capture_output=True, text=True, timeout=15)
    require(processes.returncode == 1 and not processes.stdout.strip(), "Processes are using the Photos account; stop/review them first")
    for name in ("state", "cache", "originals", "demo-media"):
        directory = OLD / name
        require(directory.is_dir() and directory.resolve() == directory and directory.stat().st_uid == user.pw_uid
                and not directory.stat().st_mode & 0o077 and directory.stat().st_dev == OLD.stat().st_dev,
                "Legacy runtime directory identity/permissions differ")
        if name != "demo-media":
            require(not any(directory.iterdir()), "Application data/cache/storage already exists; no automatic transition")
    manifest = manifest_from_bundle(bundle, setup["manifest_sha256"])
    ops.verify_media(OLD / "demo-media", manifest, user)
    text, values = read_environment(OLD_ENV, setup["id"])
    marker = OLD_CONFIG / "photos-pilot-setup-id"
    ops.private_root_file(marker)
    require(marker.read_text() == setup["id"] + "\n", "PostgreSQL ownership marker differs")
    rows = ops.cluster_rows(ops.run(["pg_lsclusters", "--no-header"], quiet=True))
    ours = [row for row in rows if row[:2] == ["18", "photos_pilot"]]
    require(len(ours) == 1 and ours[0][2:] == ["55432", "online", "postgres", "/var/lib/postgresql/18/photos_pilot"],
            "Expected online, isolated historical cluster on port 55432")
    require(not any(row[:2] == ["18", "photos"] or (row[2] == "55432" and row[:2] != ["18", "photos_pilot"])
                    for row in rows), "PostgreSQL cluster/port collision")
    ops.checked_ext4(Path(ours[0][5]))
    require(sql("SHOW listen_addresses;") == "127.0.0.1", "Historical database must be loopback-only")
    expected = "photos-pilot-setup:" + setup["id"]
    role = sql("SELECT rolname||'|'||rolsuper::text||'|'||rolcreatedb::text||'|'||rolcreaterole::text||'|'||rolreplication::text||'|'||rolbypassrls::text||'|'||rolcanlogin::text||'|'||COALESCE(shobj_description(oid,'pg_authid'),'')||'|'||(rolpassword LIKE 'SCRAM-SHA-256$%')::text FROM pg_authid WHERE rolname='photos_pilot';")
    require(role == "photos_pilot|false|false|false|false|false|true|" + expected + "|true", "Role ownership/privileges/SCRAM differ")
    require(sql("SELECT count(*) FROM pg_roles WHERE rolname='photos';") == "0", "Target database role exists")
    require(sql("SELECT count(*) FROM pg_auth_members WHERE member=(SELECT oid FROM pg_roles WHERE rolname='photos_pilot') OR roleid=(SELECT oid FROM pg_roles WHERE rolname='photos_pilot');") == "0",
            "Unexpected role memberships")
    require(sql("SELECT datname FROM pg_database WHERE NOT datistemplate ORDER BY datname;") == "photos_pilot\npostgres",
            "Unexpected databases in the historical cluster")
    database = sql("SELECT pg_get_userbyid(datdba)||'|'||pg_encoding_to_char(encoding)||'|'||COALESCE(shobj_description(oid,'pg_database'),'') FROM pg_database WHERE datname='photos_pilot';")
    require(database == "photos_pilot|UTF8|" + expected, "Database ownership/encoding/marker differs")
    require(sql("SELECT count(*) FROM pg_stat_activity WHERE datname='photos_pilot';") == "0", "Database has active sessions")
    require(sql("SELECT count(*) FROM pg_namespace WHERE nspname='photos';", "photos_pilot") == "0",
            "Application schema exists; not an unused bootstrap")
    require(sql("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname NOT LIKE 'pg_%' AND n.nspname <> 'information_schema' AND c.relkind IN ('r','p','m','v','f','S');", "photos_pilot") == "0",
            "User data exists; transition requires separate recovery review")
    require(sql("SELECT count(*) FROM pg_extension e JOIN pg_namespace n ON n.oid=e.extnamespace WHERE e.extname='vector' AND n.nspname='public';", "photos_pilot") == "1",
            "Expected pgvector extension is missing")
    config_files = {}
    for name in ("postgresql.conf", "pg_hba.conf", "pg_ident.conf", "start.conf"):
        path = OLD_CONFIG / name
        require(path.is_file() and path.resolve() == path, "Canonical PostgreSQL configuration required")
        config_files[name] = path.read_bytes()
    return setup, user, manifest, text, values, rows, config_files


def dump(path, command):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as output:
        result = subprocess.run(command, stdout=output, stderr=subprocess.PIPE, timeout=120,
                                env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"})
        require(result.returncode == 0, "Database safety dump failed; captured stderr not printed")
        output.flush()
        os.fsync(output.fileno())
    require(path.stat().st_size > 0, "Empty safety dump")
    ops.sync_dir(path.parent)


def execute(bundle):
    checked = preflight(bundle)
    setup, user, manifest, text, values, rows, config_files = checked
    journal = {"format": "photos-layout-migration-v1", "id": setup["id"], "step": "preflight"}

    def record(step):
        journal["step"] = step
        temporary = JOURNAL.with_name(".photos-layout-" + os.urandom(8).hex())
        ops.new_private(temporary, json.dumps(journal, indent=2) + "\n")
        temporary.replace(JOURNAL)
        ops.sync_dir(JOURNAL.parent)

    # Exclusive journal/lock: interruption is fail-closed, never a replay.
    fd = os.open(JOURNAL, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        lock.write(json.dumps(journal))
        lock.flush()
        os.fsync(lock.fileno())
        backup = JOURNAL.parent / ("photos-layout-backup-" + setup["id"])
        backup.mkdir(mode=0o700)
        ops.new_private(backup / "environment.before", text)
        ops.new_private(backup / "setup.before.json", json.dumps(setup, indent=2) + "\n")
        for name, content in config_files.items():
            ops.new_private(backup / name, content.decode())
        common = ["runuser", "-u", "postgres", "--"]
        dump(backup / "database.dump", [*common, str(PG / "pg_dump"), "-h", "/var/run/postgresql",
                                      "-p", "55432", "-d", "photos_pilot", "-Fc"])
        dump(backup / "roles.sql", [*common, str(PG / "pg_dumpall"), "-h", "/var/run/postgresql",
                                   "-p", "55432", "--globals-only"])
        ops.run([str(PG / "pg_restore"), "--list", str(backup / "database.dump")], quiet=True)
        journal["backup"] = str(backup)
        journal["backup_sha256"] = {name: ops.sha256(backup / name) for name in
                                    ("database.dump", "roles.sql", "environment.before", "setup.before.json", *config_files)}
        record("safety-backup-complete")
        # Recheck immediately before mutation; count sessions/fixtures again.
        require(sql("SELECT count(*) FROM pg_stat_activity WHERE datname='photos_pilot';") == "0", "A database session appeared; stop/review")
        ops.verify_media(OLD / "demo-media", manifest, user)
        marker = "photos-setup:" + setup["id"]
        rename_database_and_role(setup["id"])
        record("database-and-role-renamed")
        ops.run(["pg_renamecluster", "18", "photos_pilot", "photos"], timeout=180)
        record("cluster-renamed")
        marker_path = NEW_CONFIG / "photos-pilot-setup-id"
        require(marker_path.read_text() == setup["id"] + "\n" and not (NEW_CONFIG / "photos-setup-id").exists(),
                "Cluster marker changed")
        marker_path.rename(NEW_CONFIG / "photos-setup-id")
        ops.sync_dir(NEW_CONFIG)
        OLD.rename(NEW)
        ops.sync_dir(NEW.parent)
        record("storage-root-renamed")
        require(OLD_ENV.read_text() == text, "Legacy environment changed during migration")
        values["PHOTOS_DATABASE_URL"] = values["PHOTOS_DATABASE_URL"].replace("://photos_pilot:", "://photos:").replace("/photos_pilot?", "/photos?")
        for key in ("PHOTOS_DATA", "PHOTOS_CACHE", "PHOTOS_ORIGINALS", "PHOTOS_INGEST_ROOTS"):
            values[key] = str(NEW) + values[key][len(str(OLD)):]
        ops.new_private(NEW_ENV, "# " + marker + "\n" + "".join(f"{key}={value}\n" for key, value in values.items()))
        OLD_ENV.unlink()  # Exact verified original retained in root-private backup.
        ops.sync_dir(OLD_ENV.parent)
        record("environment-renamed")
        ops.run(["usermod", "--home", str(NEW), "--comment", "photos-setup-" + setup["id"], "photos"])
        setup["format"] = "photos-setup-v1"
        setup["layout_migrated_at"] = int(time.time())
        temporary = NEW / ".setup-state-new"
        ops.new_private(temporary, json.dumps(setup, indent=2) + "\n")
        temporary.replace(NEW / "setup-state.json")
        ops.sync_dir(NEW)
        record("ownership-receipt-updated")
        final_user = pwd.getpwnam("photos")
        require(final_user.pw_gecos == "photos-setup-" + setup["id"] and final_user.pw_dir == str(NEW),
                "Account marker final verification failed")
        ops.verify_media(NEW / "demo-media", manifest, user)
        require(sql("SHOW server_encoding;", "photos") == "UTF8", "Database encoding verification failed")
        require(sql("SELECT count(*) FROM pg_extension e JOIN pg_namespace n ON n.oid=e.extnamespace WHERE e.extname='vector' AND n.nspname='public';", "photos") == "1",
                "pgvector final verification failed")
        # Real password login without password argv or stdout.
        match = re.fullmatch(r"postgresql://photos:([A-Za-z0-9_-]+)@127\.0\.0\.1:55432/photos\?sslmode=disable",
                             values["PHOTOS_DATABASE_URL"])
        require(match is not None, "Stable URL validation failed")
        ops.run([str(PG / "psql"), "-X", "-w", "-A", "-t", "-h", "127.0.0.1",
                 "-p", "55432", "-U", "photos", "-d", "photos", "-c", "SELECT 1;"],
                env={"PATH": "/usr/bin:/bin", "PGPASSWORD": match[1], "PGSSLMODE": "disable",
                     "PGCONNECT_TIMEOUT": "5", "LC_ALL": "C"}, quiet=True)
        after = ops.cluster_rows(ops.run(["pg_lsclusters", "--no-header"], quiet=True))
        require([row for row in rows if row[:2] != ["18", "photos_pilot"]] ==
                [row for row in after if row[:2] != ["18", "photos"]],
                "Other cluster metadata changed; review before proceeding")
        require(any(row == ["18", "photos", "55432", "online", "postgres", "/var/lib/postgresql/18/photos"] for row in after),
                "Stable cluster final verification failed")
        journal["complete"] = True
        record("complete")
    print("Stable Photos names verified. Demo bytes/credentials preserved; nginx, tunnels and other apps were not targeted.")
    print("Private safety copies: " + str(backup) + "; these are local, not independent backups.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, help="Original uploaded demo bundle.tar from the successful historical bootstrap")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    print("One-time bootstrap-only transition: photos-pilot/photos_pilot -> photos. Port 55432 remains unchanged.")
    if not args.check and not args.execute:
        print("PLAN ONLY. Pass --bundle PATH --check first; no connections or changes made.")
        return
    require(args.bundle is not None, "--bundle is required to authenticate every original demo checksum")
    if args.check:
        preflight(args.bundle)
        print("Read-only checks passed. No names/files/services changed.")
        return
    require(sys.stdin.isatty(), "Interactive confirmation required")
    require(input("Type RENAME PHOTOS BOOTSTRAP to proceed: ").strip() == "RENAME PHOTOS BOOTSTRAP", "Cancelled")
    execute(args.bundle)


if __name__ == "__main__":
    try:
        main()
    except (Refused, OSError, ValueError, KeyError, subprocess.SubprocessError, tarfile.TarError) as error:
        print("Transition stopped: " + (str(error) if isinstance(error, Refused) else type(error).__name__), file=sys.stderr)
        print("No automatic rollback/replay. Inspect the root-private migration journal and safety copies before recovery.", file=sys.stderr)
        sys.exit(1)
