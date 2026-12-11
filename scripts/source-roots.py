#!/usr/bin/env python3
"""Explicit, journaled Photos source approval; never registers/indexes real media."""
import argparse
import copy
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys

sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("photos_source_manager", Path(__file__).with_name("manage-server.py"))
manager = importlib.util.module_from_spec(spec)
spec.loader.exec_module(manager)
deploy = manager.deploy
require, Refused = deploy.require, deploy.Refused


def files():
    return {"environment": deploy.ENV, "unit": deploy.UNIT,
            "roots": deploy.STORAGE / "source-roots.json",
            "guard": deploy.PREFIX / "source-roots-guard.py"}


def journal_path():
    return deploy.STORAGE / "source-roots-operation.json"


def pending_path():
    return deploy.STORAGE / "source-roots.pending"


def read_file(path, private=False):
    if not path.exists():
        require(not path.is_symlink(), "Configuration cannot be a symlink")
        return None
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
            "Configuration must be an owned, nonwritable regular file")
    if private:
        deploy.private_file(path)
    return path.read_text()


def capture():
    return {key: read_file(path, key in ("environment", "roots")) for key, path in files().items()}


def write(path, text, mode=0o600):
    temporary = path.with_name(".photos-source-write-" + secrets.token_hex(8))
    deploy.new_file(temporary, text, mode)
    # The mount guard must remain readable by the unprivileged service even
    # when the operator uses umask 077. Secret files still receive exactly 600.
    temporary.chmod(mode)
    with temporary.open("rb") as stream:
        os.fsync(stream.fileno())
    temporary.replace(path)
    deploy.sync_directory(path.parent)


def save(operation, phase=None):
    if phase:
        operation["phase"] = phase
    write(journal_path(), json.dumps(operation, indent=2) + "\n")


def pending(operation, create):
    path = pending_path()
    if path.exists() or path.is_symlink():
        deploy.private_file(path)
        require(path.read_text() == operation["id"] + "\n", "Pending flag belongs to a different operation")
        if not create:
            path.unlink()
            deploy.sync_directory(path.parent)
    elif create:
        deploy.new_file(path, operation["id"] + "\n")


def replace_files(operation, target):
    # Forward installs the mount guard/unit before exposing the new environment.
    order = ("guard", "unit", "roots", "environment") if target == "after" else ("environment", "roots", "unit", "guard")
    for key in order:
        path = files()[key]
        actual = read_file(path, key in ("environment", "roots"))
        require(actual in (operation["before"][key], operation["after"][key]),
                "Configuration changed outside this operation; preserved")
        wanted = operation[target][key]
        if actual == wanted:
            continue
        if wanted is None:
            path.unlink()  # Only an exact known after-file, never an arbitrary path.
            deploy.sync_directory(path.parent)
        else:
            write(path, wanted, 0o600 if key in ("environment", "roots") else 0o644)


def preflight(setup):
    state = manager.lifecycle()
    receipt, _, version, _ = manager.preflight(setup, state)
    require(version >= 6, "Deploy the current schema/application with make update before configuring real sources")
    current = deploy.PREFIX / "releases" / receipt["release"]
    deploy.require_matching_coordinator(current)
    for name in ("source-roots.py", "source-roots-guard.py"):
        require(deploy.digest(current / "scripts" / name) == deploy.digest(Path(__file__).with_name(name)),
                "Run make update first: active source-management code differs from this checkout")
    require(not pending_path().exists() and not pending_path().is_symlink(),
            "Pending source operation flag exists; use make source-recover")
    if not (deploy.STORAGE / "source-roots.json").exists():
        require(not files()["guard"].exists() and not files()["guard"].is_symlink(), "Unrecorded mount-guard file; preserved")
    return receipt, current


def candidate(root, access):
    path = deploy.source_guard().path_text(root)
    require(path.is_dir() and path.resolve() == path, "Source root must exist and be canonical, without symlinks")
    entry = {"path": str(path), "access": access, **deploy.source_guard().mount_info(path)}
    deploy.validate_source_roots([entry])
    for protected in deploy.source_protected_paths():
        separate(path, protected)
    roots = copy.deepcopy(deploy.source_roots())
    existing = next((item for item in roots if item["path"] == str(path)), None)
    if existing:
        require(all(existing[k] == entry[k] for k in ("mount", "fstype", "uuid")), "Existing root's mount identity changed; review rather than reapprove a different disk")
        require(existing["access"] == access or (existing["access"] == "read-only" and access == "read-write"),
                "Automatic source access downgrades/removal are not supported")
        roots[roots.index(existing)] = entry
    else:
        for approved in [deploy.STORAGE / "demo-media", *[Path(item["path"]) for item in roots]]:
            separate(path, approved)
        roots.append(entry)
    deploy.validate_source_roots(roots)
    return entry, roots


def separate(left, right):
    require(not left.is_relative_to(right) and not right.is_relative_to(left), "Source roots overlap")
    for root, other in ((left, right), (right, left)):
        if not root.exists():
            continue
        identity = root.stat()
        for parent in [other, *other.parents]:
            if parent.exists():
                actual = parent.stat()
                require((actual.st_dev, actual.st_ino) != (identity.st_dev, identity.st_ino),
                        "Source root aliases protected/existing storage")


def access_check(current, roots):
    try:
        deploy.run(["runuser", "-u", "photos", "--", "/usr/bin/python3", "-B", "-I",
                    current / "scripts/source-roots-guard.py", "--spec", deploy.source_guard().encode(roots), "--access-only"])
    except Refused as error:
        raise Refused("Photos user access check failed. Review directory traversal/read access and, for read-write roots, write access and mount options. No chmod/chown or mount changes were attempted. " + str(error)) from error


def stop_task(operation):
    task = operation.get("task")
    if not task:
        return
    require(task == f"photos-roots-{operation['id']}.service", "Unexpected task identity; no unrelated unit will be stopped")
    loaded = deploy.run(["systemctl", "show", task, "--property=LoadState", "--value"], allowed=(0, 1, 4))
    if loaded != "not-found":
        deploy.run(["systemctl", "stop", task])
        require(deploy.run(["systemctl", "show", task, "--property=ActiveState", "--value"], allowed=(0, 1, 4))
                in ("inactive", "failed"), "Source probe did not stop")


def full_probe(current, entry, roots, operation):
    task = f"photos-roots-{operation['id']}.service"
    operation["task"] = task
    save(operation, "probing")
    properties = [*deploy.runtime_properties(roots), f"WorkingDirectory={current}",
                  "RuntimeMaxSec=60", "TimeoutStopSec=10", "KillMode=control-group"]
    argv = ["systemd-run", "--quiet", "--wait", "--pipe", "--collect", "--unit=" + task]
    for prop in properties:
        argv.append("--property=" + prop)
    path = Path(entry["path"])
    identity = path.stat()
    require(deploy.source_guard().mount_info(path) == {k: entry[k] for k in ("mount", "fstype", "uuid")},
            "Source mount changed before the runtime probe")
    after = path.stat()
    require((identity.st_dev, identity.st_ino) == (after.st_dev, after.st_ino), "Source changed during mount verification")
    command = ["/usr/bin/python3", "-B", "-I", current / "scripts/source-roots-guard.py",
               "--spec", deploy.source_guard().encode([entry]), "--runtime-device", str(identity.st_dev)]
    if entry["access"] == "read-write":
        command.append("--probe")
    deploy.run([*argv, "--", *command], timeout=85)
    operation.pop("task")
    save(operation, "prepared")


def roots_from(text):
    if text is None:
        return []
    require(isinstance(text, str), "Invalid source receipt text")
    config = json.loads(text)
    require(isinstance(config, dict) and config.get("format") == "photos-source-roots-v1", "Invalid source receipt")
    return deploy.validate_source_roots(config["roots"])


def validate_record(operation):
    require(isinstance(operation, dict) and operation.get("format") == "photos-source-operation-v1"
            and isinstance(operation.get("id"), str) and re.fullmatch("[a-f0-9]{16}", operation["id"]),
            "Invalid source recovery record")
    require(operation.get("phase") not in ("complete", "recovered"), "Source operation already finished")
    require(operation.get("phase") in ("prepared", "probing", "stopping", "installing", "starting"), "Unknown source operation phase")
    require(set(operation.get("before", {})) == set(files()) == set(operation.get("after", {})),
            "Recovery file inventory differs")
    for side in ("before", "after"):
        bundle = operation[side]
        require(isinstance(bundle["environment"], str) and isinstance(bundle["unit"], str)
                and all(value is None or isinstance(value, str) for value in bundle.values()), "Invalid recovery file contents")
        roots = roots_from(bundle["roots"])
        deploy.validate_environment(bundle["environment"], roots)
        require(bundle["unit"] == deploy.service_text(roots), "Recovery unit template differs; no automatic overwrite")
        if bundle["roots"] is not None:
            config = json.loads(bundle["roots"])
            require(isinstance(bundle["guard"], str), "Missing recovery guard contents")
            require(config["guard_sha256"] == hashlib.sha256(bundle["guard"].encode()).hexdigest(),
                    "Recovery guard hash differs")


def recover(setup, *, finish=False, operation=None):
    if operation is None:
        deploy.private_file(journal_path())
        operation = json.loads(journal_path().read_text())
    validate_record(operation)
    for side in ("before", "after"):
        if operation[side]["roots"] is not None:
            require(json.loads(operation[side]["roots"])["setup_id"] == setup["id"], "Recovery source receipt belongs to another deployment")
    receipt = deploy.load_state(setup)
    require(deploy.digest(deploy.STATE) == operation["deployment_sha256"]
            and (deploy.PREFIX / "current").resolve().name == receipt["release"] == operation["release"],
            "Deployment/release changed outside this source operation")
    manager.service_identity()
    actual = capture()
    require(all(actual[key] in (operation["before"][key], operation["after"][key]) for key in files()),
            "Unexpected configuration edit; preserved for operator review")
    if finish:
        require(actual == operation["after"], "Finish requires a complete, unchanged new configuration")
    stop_task(operation)
    if operation["phase"] in ("probing", "prepared") and actual == operation["before"] and not pending_path().exists():
        save(operation, "recovered")
        print("Source probe/configuration failed before service changes. Existing Photos configuration retained.")
        return
    pending(operation, True)
    deploy.run(["systemctl", "stop", deploy.SERVICE])
    manager.process_idle()
    target = "after" if finish else "before"
    wanted_roots = roots_from(operation[target]["roots"])
    values = deploy.validate_environment(operation["before"]["environment"], roots_from(operation["before"]["roots"]))
    registered = json.loads(deploy.database_query(
        "SELECT COALESCE(json_agg(path)::text,'[]') FROM photos.library_sources WHERE NOT retired;", values=values))
    approved = [deploy.STORAGE / "demo-media", *[Path(root["path"]) for root in wanted_roots]]
    require(isinstance(registered, list) and all(isinstance(path, str) and any(Path(path).is_relative_to(root) for root in approved)
                                                for path in registered),
            "Registered sources require the new roots. Rollback refused; use make source-recover FINISH=1 after reviewing storage/configuration")
    access_check(deploy.PREFIX / "releases" / receipt["release"], wanted_roots)
    replace_files(operation, target)
    deploy.run(["systemctl", "daemon-reload"])
    pending(operation, False)
    try:
        deploy.run(["systemctl", "start", deploy.SERVICE])
        manager.wait_healthy(receipt)
    except BaseException:
        pending(operation, True)
        deploy.run(["systemctl", "stop", deploy.SERVICE])
        raise
    save(operation, "complete" if finish else "recovered")
    print("Photos source configuration healthy. No catalog/media restore or source registration was performed.")


def add(setup, receipt, current, entry, roots):
    before = capture()
    require(before["environment"] is not None and before["unit"] == deploy.service_text(), "Installed source configuration differs")
    guard_text = (current / "scripts/source-roots-guard.py").read_text()
    config = {"format": "photos-source-roots-v1", "setup_id": setup["id"], "roots": roots,
              "guard_sha256": hashlib.sha256(guard_text.encode()).hexdigest()}
    after = dict(before)
    after["guard"] = guard_text
    after["roots"] = json.dumps(config, indent=2) + "\n"
    lines = before["environment"].splitlines()
    after["environment"] = "\n".join(
        "PHOTOS_INGEST_ROOTS=" + ":".join([str(deploy.STORAGE / "demo-media"), *[root["path"] for root in roots]])
        if line.startswith("PHOTOS_INGEST_ROOTS=") else line for line in lines) + "\n"
    after["unit"] = deploy.service_text(roots)
    deploy.validate_environment(after["environment"], roots)
    if before == after:
        print("This verified source root/access is already approved; nothing changed.")
        return
    operation = {"format": "photos-source-operation-v1", "id": secrets.token_hex(8),
                 "phase": "prepared", "release": receipt["release"],
                 "deployment_sha256": deploy.digest(deploy.STATE), "before": before, "after": after}
    save(operation)
    try:
        full_probe(current, entry, roots, operation)
        require(capture() == before, "Configuration changed during probe; external edits preserved")
        pending(operation, True)
        save(operation, "stopping")
        deploy.run(["systemctl", "stop", deploy.SERVICE])
        manager.process_idle()
        save(operation, "installing")
        replace_files(operation, "after")
        require(capture() == after, "Configuration changed during installation")
        deploy.run(["systemctl", "daemon-reload"])
        save(operation, "starting")
        pending(operation, False)
        deploy.run(["systemctl", "start", deploy.SERVICE])
        manager.wait_healthy(receipt)
        save(operation, "complete")
        print("Approved source root: " + entry["path"] + " (" + entry["access"] + ").")
        print("Existing roots retained. Add the folder in Library settings, scan, review, then explicitly start indexing.")
    except BaseException:
        try:
            recover(setup, operation=operation)
        except BaseException:
            operation["recovery_blocked"] = True
            save(operation)
            print("Source configuration recovery blocked; inspect make status/logs and run make source-recover. Do not delete receipts.", file=sys.stderr)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preview", "add", "recover"))
    parser.add_argument("--root")
    parser.add_argument("--access", choices=("read-only", "read-write"), default="read-only")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--finish", action="store_true")
    args = parser.parse_args()
    require(args.action == "recover" or args.root is not None, "Supply ROOT=/absolute/source/path")
    require(not args.finish or args.action == "recover", "FINISH=1 is only for source recovery")
    setup, _ = deploy.prerequisites(runtime=args.action != "recover")
    fd = os.open(deploy.STORAGE / "deployment.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action == "recover":
            require(args.execute, "Recovery requires explicit --execute")
            recover(setup, finish=args.finish)
            return
        receipt, current = preflight(setup)
        entry, roots = candidate(args.root, args.access)
        access_check(current, roots)
        print(f"Source preview: {entry['path']} | {entry['access']} | {entry['fstype']} | mount {entry['mount']} | UUID {entry['uuid']}")
        print("Demo/existing roots retained. No chmod/chown, mount, nginx, tunnel, PostgreSQL administration or automatic indexing.")
        if args.action == "preview" or not args.execute:
            print("Read-only preview. source-add will test a disposable fixture for read-write access, then restart only Photos.")
            return
        deploy.DIAGNOSTICS = True
        add(setup, receipt, current, entry, roots)


if __name__ == "__main__":
    try:
        main()
    except (Refused, OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as error:
        raise SystemExit("Photos source configuration stopped: " + (str(error) if isinstance(error, (Refused, RuntimeError)) else type(error).__name__))
    except KeyboardInterrupt:
        raise SystemExit("Interrupted. Run make source-recover before more maintenance.")
