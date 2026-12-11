#!/usr/bin/env python3
"""Photos-only update/rollback/recovery. Called by make, never sudo make.

No nginx/tunnel/package/role changes, media adoption, retention or data restores.
Every transition stops Photos and checkpoints PostgreSQL without opening an app
binary or copying media. Never restart old code on a newer schema.
"""
import argparse
import copy
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time

sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("photos_deploy", Path(__file__).with_name("deploy-server.py"))
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)
require, Refused = deploy.require, deploy.Refused
LIFECYCLE = deploy.STORAGE / "update-state.json"
TERMINAL = {"complete", "recovered"}
ENVIRONMENT = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}


def save(value):
    temporary = LIFECYCLE.with_name(".update-state-" + secrets.token_hex(8))
    deploy.new_file(temporary, json.dumps(value, indent=2) + "\n")
    temporary.replace(LIFECYCLE)
    deploy.sync_directory(LIFECYCLE.parent)


def lifecycle():
    if not LIFECYCLE.exists():
        require(not LIFECYCLE.is_symlink(), "Lifecycle state must not be a symlink")
        return {"format": "photos-lifecycle-v1"}
    deploy.private_file(LIFECYCLE)
    result = json.loads(LIFECYCLE.read_text())
    require(result.get("format") == "photos-lifecycle-v1", "Unexpected lifecycle state format")
    return result


def release_id(value):
    require(isinstance(value, str) and re.fullmatch("photos-[a-f0-9]{20}", value), "Invalid release identity")
    return value


def current_id():
    link = deploy.PREFIX / "current"
    require(link.is_symlink(), "Expected installed current release symlink")
    directory = link.resolve()
    require(directory.parent == deploy.PREFIX / "releases", "Current link escapes release directory")
    info = deploy.checked_release(directory)
    require(info["id"] == directory.name, "Current release identity differs")
    deploy.immutable_release(directory)
    return info["id"]


def verify_release(value):
    directory = deploy.PREFIX / "releases" / release_id(value)
    require(directory.resolve() == directory and not directory.is_symlink(), "Release path must be canonical, not a symlink")
    info = deploy.checked_release(directory)
    require(info["id"] == value, "Retained release identity differs")
    deploy.immutable_release(directory)
    return info


def previous_id():
    path = deploy.PREFIX / "previous"
    if not path.exists() and not path.is_symlink():
        return None
    require(path.is_symlink(), "Previous must be an owned release symlink, not a real file/directory")
    directory = path.resolve()
    require(directory.parent == deploy.PREFIX / "releases", "Previous link escapes releases")
    verify_release(directory.name)
    return directory.name


def previous_link(value):
    path = deploy.PREFIX / "previous"
    if value is None:
        require(path.is_symlink(), "Only the recorded previous symlink may be removed")
        path.unlink()
    else:
        verify_release(value)
        temporary = deploy.PREFIX / (".previous-" + secrets.token_hex(8))
        temporary.symlink_to(deploy.PREFIX / "releases" / value)
        temporary.replace(path)
    deploy.sync_directory(deploy.PREFIX)


def service_identity():
    require(deploy.run(["systemctl", "show", deploy.SERVICE, "--property=FragmentPath", "--value"]) == str(deploy.UNIT),
            "Photos service fragment differs")
    require(deploy.run(["systemctl", "show", deploy.SERVICE, "--property=DropInPaths", "--value"]) == "",
            "Photos service has unreviewed drop-ins")


def installed(setup, *, transitioning=False):
    state = deploy.load_state(setup)
    require(state.get("installed") and state.get("bootstrap_disabled"), "Finish initial installation/administrator bootstrap first")
    check = copy.deepcopy(state)
    if transitioning:
        check["release"] = current_id()
    deploy.verify_owned(check)  # Refuses changed service/site templates: never overwrite them.
    service_identity()
    if state.get("proxy_enabled"):
        require(deploy.ENABLED.is_symlink() and os.readlink(deploy.ENABLED) == str(deploy.SITE),
                "Enabled Photos site link differs")
    return state


def db_version():
    value = deploy.database_query('SELECT COALESCE(max(version),0) FROM photos._sqlx_migrations;')
    require(value.isdigit() and int(value) > 0, "Cannot determine initialized application schema")
    return int(value)  # Include failed/newer entries: conservative rollback refusal.

def eligible_managed_trash():
    value = deploy.database_query(
        "SELECT count(*) FROM photos.assets a WHERE a.source_id IS NULL "
        f"AND a.deleted_at<={int(time.time()) - 30 * 86400} "
        "AND EXISTS(SELECT 1 FROM photos.resources r WHERE r.asset_id=a.id AND r.status='verified');")
    require(value.isdigit(), "Cannot preview managed Trash retention")
    return int(value)


def snapshots(user):
    directory = deploy.STORAGE / "deploy-snapshots"
    require(directory.is_dir() and directory.resolve() == directory and directory.stat().st_uid == user.pw_uid
            and not directory.stat().st_mode & 0o077, "Snapshot directory ownership/permissions differ")
    return directory


def checkpoint(state, operation, phase):
    operation["phase"] = phase
    state["operation"] = operation
    save(state)


def task(state, operation, directory, command, name, *, timeout):
    require(name in ("backup", "doctor"), "Unsupported maintenance task")
    unit = f"photos-maint-{operation['id']}-{name}.service"
    operation["task"] = unit
    save(state)
    argv = ["systemd-run", "--quiet", "--wait", "--pipe", "--collect", "--unit=" + unit]
    deploy.verify_source_mounts()
    properties = [*deploy.maintenance_properties(), f"WorkingDirectory={directory}", f"EnvironmentFile={deploy.ENV}",
                  f"Environment=PATH={directory}/deploy/media-sandbox:/usr/bin:/bin",
                  f"RuntimeMaxSec={timeout}", "TimeoutStopSec=30", "KillMode=control-group"]
    for value in properties:
        argv += ["--property=" + value]
    deploy.run([*argv, "--", *command], timeout=timeout + 45)
    operation.pop("task", None)
    save(state)


def stop_task(operation):
    unit = operation.get("task")
    if not unit:
        return
    require(re.fullmatch(r"photos-maint-" + operation["id"] + r"-(backup|doctor)\.service", unit),
            "Maintenance task identity differs; no unrelated unit will be stopped")
    load = deploy.run(["systemctl", "show", unit, "--property=LoadState", "--value"], allowed=(0, 1, 4))
    if load != "not-found":
        deploy.run(["systemctl", "stop", unit])
        require(deploy.run(["systemctl", "show", unit, "--property=ActiveState", "--value"], allowed=(0, 1, 4))
                in ("inactive", "failed"), "Maintenance task is not stopped")


def process_idle():
    path = deploy.STORAGE / "state/process.lock"
    require(path.is_file() and not path.is_symlink(), "Expected application process lock")
    with path.open("r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def activate(target, snapshot):
    # The URL is passed only through a protected subprocess environment, not argv.
    deploy.run(["/usr/bin/python3", "-B", "-I", Path(__file__).with_name("release.py"),
                "activate", target, "--prefix", deploy.PREFIX, "--state", deploy.STORAGE / "state",
                "--backup", snapshot, "--execute"], env=ENVIRONMENT | deploy.environment())


def checkpoint_tools(current, target):
    # Both releases were inventory/ownership verified by preflight/transition.
    # After rolling back to legacy code, a second same-schema rollback must
    # still use the retained checkpoint-capable helper, not the legacy CLI.
    for value in (target, current):
        directory = deploy.PREFIX / "releases" / value
        script = directory / "scripts/release.py"
        if script.is_file() and "\ndef catalog_checkpoint(" in script.read_text():
            return directory
    raise Refused("No verified catalog-checkpoint helper available; use make update first")


def wait_healthy(receipt):
    deploy.wait_ready()
    if receipt.get("proxy_enabled"):
        for attempt in range(3):
            try:
                deploy.https_ready(receipt["nginx_listeners"])
                return
            except (Refused, OSError, subprocess.SubprocessError):
                if attempt == 2:
                    raise
                time.sleep(1)


def restore_previous(operation):
    current = previous_id()
    require(current in (operation.get("previous_before"), operation["from"]),
            "Previous symlink changed outside this operation")
    wanted = operation.get("previous_before")
    if current != wanted:
        previous_link(wanted)


def recover(state, setup):
    operation = state.get("operation")
    require(isinstance(operation, dict) and re.fullmatch("[a-f0-9]{16}", operation.get("id", "")),
            "No valid pending operation to recover")
    require(operation.get("kind") in ("update", "rollback"), "Unexpected operation type")
    require(operation.get("phase") not in TERMINAL, "Operation has already finished")
    old, target = release_id(operation["from"]), release_id(operation["to"])
    old_info, _ = verify_release(old), verify_release(target)
    receipt = installed(setup, transitioning=True)
    require(current_id() in (old, target) and receipt["release"] in (old, target), "Current release changed outside this operation")
    before = copy.deepcopy(operation["deployment_before"])
    actual = copy.deepcopy(receipt)
    before.pop("release", None)
    actual.pop("release", None)
    require(before == actual, "Deployment configuration/receipt changed outside this operation")
    stop_task(operation)  # A timed-out systemd-run launcher may leave a live unit.
    deploy.run(["systemctl", "stop", deploy.SERVICE])
    process_idle()
    version = db_version()
    require(version == operation["schema_before"] == old_info["schema_version"],
            "Database schema advanced or differs: old-code recovery refused. Photos remains stopped; forward-fix or independently restore to EMPTY destinations")
    checkpoint(state, operation, "recovering")
    if current_id() != old:
        snapshot = deploy.STORAGE / "deploy-snapshots" / f"{operation['kind']}-{operation['id']}"
        require(str(snapshot) == operation["snapshot"], "Snapshot path differs")
        # Refuses incomplete/stale snapshots or mismatched schema/checksums.
        activate(old, snapshot)
    restore_previous(operation)
    receipt["release"] = old
    deploy.save(receipt)
    deploy.run(["systemctl", "start", deploy.SERVICE])
    wait_healthy(receipt)
    state["current"] = old
    state["previous"] = operation.get("previous_before")
    checkpoint(state, operation, "recovered")
    print("Previous code is healthy again. Database/media were NOT restored or deleted; failed candidate and snapshot retained.")


def preflight(setup, state):
    operation = state.get("operation")
    require(not operation or operation.get("phase") in TERMINAL,
            "An operation is pending; run make status / make recover, not another update")
    receipt = installed(setup)
    active = current_id()
    require(active == receipt["release"], "Current link and deployment receipt differ")
    previous = previous_id()
    require(previous == state.get("previous"), "Previous link differs from lifecycle receipt")
    version = db_version()
    info = verify_release(active)
    require(info["schema_version"] == version, "Current binary/schema differ; review before updating")
    require(deploy.run(["systemctl", "is-active", deploy.SERVICE]) == "active", "Photos must be active before a new transition")
    deploy.ready(deploy.APP_PORT)
    deploy.tls_prerequisites(receipt["access_sha256"])
    if receipt.get("proxy_enabled"):
        deploy.https_ready(receipt["nginx_listeners"])
    return receipt, info, version, previous


def unchanged(setup, receipt, previous):
    require(installed(setup) == receipt and current_id() == receipt["release"],
            "Current deployment changed outside this operation")
    require(previous_id() == previous, "Previous reference changed outside this operation")


def transition(args, setup, user, state):
    receipt, old_info, version, previous = preflight(setup, state)
    parent = snapshots(user)
    if args.action == "update":
        require(args.release is not None, "Update requires a built Linux release")
        candidate = deploy.checked_release(args.release)
        deploy.require_matching_coordinator(args.release)
        require(deploy.digest(args.release / "scripts/manage-server.py") == deploy.digest(Path(__file__).resolve()),
                "Candidate management code differs from this command")
        require(candidate["schema_version"] >= version, "Candidate predates the database schema")
        if candidate["id"] == old_info["id"]:
            print("This verified release is already active; nothing stopped or changed.")
            return
        destination = deploy.PREFIX / "releases" / candidate["id"]
        if destination.exists() or destination.is_symlink():
            require(verify_release(candidate["id"]) == candidate, "Existing candidate directory differs")
        else:
            deploy.release_tool().stage(args.release, deploy.PREFIX)
        target = candidate["id"]
        require(verify_release(target) == candidate, "Staged candidate differs")
    else:
        require(previous is not None, "No previous successful release recorded yet")
        target = previous
        candidate = verify_release(target)
        require(candidate["schema_version"] == version, "Code rollback refused: previous binary and live schema differ; restore matching data into EMPTY destinations or forward-fix")
    if candidate["schema_version"] >= 6:
        print(f"Automatic managed Trash cleanup is enabled by this release: {eligible_managed_trash()} existing assets eligible at 30 days. Indexed Trash remains manual-only.")
    token = secrets.token_hex(8)
    operation = {"id": token, "kind": args.action, "from": old_info["id"], "to": target,
                 "schema_before": version, "snapshot": str(parent / f"{args.action}-{token}"),
                 "previous_before": previous, "deployment_before": copy.deepcopy(receipt),
                 "revision": args.revision, "created_at": int(time.time())}
    checkpoint(state, operation, "prepared")
    try:
        checkpoint(state, operation, "stopping")
        deploy.run(["systemctl", "stop", deploy.SERVICE])
        process_idle()
        checkpoint(state, operation, "snapshotting")
        # Use the reviewed Python helper, not either application binary: the
        # currently installed binary may predate catalog-only checkpoints, while
        # opening the candidate binary here could migrate before the dump.
        tools = checkpoint_tools(old_info["id"], target)
        task(state, operation, tools, ["/usr/bin/python3", "-B", "-I", tools / "scripts/release.py",
              "catalog-checkpoint", operation["snapshot"], "--state", deploy.STORAGE / "state",
              "--release", old_info["id"], "--execute"],
              "backup", timeout=args.backup_timeout)
        require(db_version() == version, "Database changed during backup")
        checkpoint(state, operation, "snapshot-complete")
        unchanged(setup, receipt, previous)
        checkpoint(state, operation, "activating")
        activate(target, Path(operation["snapshot"]))
        receipt["release"] = target
        deploy.save(receipt)
        checkpoint(state, operation, "migrating")
        new = deploy.PREFIX / "releases" / target
        task(state, operation, new, [new / "bin/photos", "doctor"], "doctor", timeout=300)
        require(db_version() == candidate["schema_version"], "Candidate migration version verification failed")
        checkpoint(state, operation, "starting")
        deploy.run(["systemctl", "start", deploy.SERVICE])
        wait_healthy(receipt)
        unchanged(setup, receipt, previous)
        previous_link(old_info["id"])
        state["current"], state["previous"] = target, old_info["id"]
        state["last_snapshot"] = operation["snapshot"]
        checkpoint(state, operation, "complete")
        print(f"Photos healthy: {target}. Previous: {old_info['id']}. Catalog-only checkpoint retained; no media copied. Independent media backup remains your responsibility.")
    except BaseException as error:
        # No old-code restart is attempted without querying the actual live schema.
        operation["error_type"] = type(error).__name__
        save(state)
        try:
            recover(state, setup)
        except BaseException:
            operation["recovery_blocked"] = True
            save(state)
            print("Automatic recovery blocked. Inspect make status/logs and the private update-state.json. No database/media restore or deletion was attempted.", file=sys.stderr)
        raise


def status(setup):
    state = lifecycle()
    receipt = deploy.load_state(setup)
    print("Recorded release: " + receipt["release"])
    roots_operation = deploy.STORAGE / "source-roots-operation.json"
    if roots_operation.exists() or roots_operation.is_symlink():
        deploy.private_file(roots_operation)
        source = json.loads(roots_operation.read_text())
        print("Source configuration: " + str(source.get("phase")))
        if source.get("phase") not in ("complete", "recovered"):
            print("Source configuration is pending; use make source-recover, not make recover.")
    try:
        print("Actual current: " + current_id())
    except (Refused, OSError, ValueError) as error:
        print("Current release verification failed: " + type(error).__name__)
    if state.get("operation"):
        operation = state["operation"]
        print("Last operation: " + str(operation.get("kind")) + " / " + str(operation.get("phase")))
    service_identity()
    result = subprocess.run(["systemctl", "status", deploy.SERVICE, "--no-pager"], env=ENVIRONMENT)
    healthy = False
    try:
        deploy.ready(deploy.APP_PORT)
        healthy = True
        print("Loopback readiness: healthy")
    except (OSError, Refused):
        print("Loopback readiness: FAILED")
    return 0 if result.returncode == 0 and healthy else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["preview", "update", "rollback", "recover", "status", "logs"])
    parser.add_argument("--release", type=Path)
    parser.add_argument("--revision", default="")
    parser.add_argument("--backup-timeout", type=int, default=3600)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    require(not args.revision or re.fullmatch("[a-f0-9]{40,64}", args.revision), "Invalid Git revision")
    require(60 <= args.backup_timeout <= 86400, "Snapshot timeout must be 60–86400 seconds")
    setup, user = deploy.prerequisites(runtime=args.action not in ("status", "logs"))
    if args.action == "status":
        return status(setup)
    if args.action == "logs":
        deploy.load_state(setup)
        service_identity()
        return subprocess.run(["journalctl", "-u", deploy.SERVICE, "-n", "100", "--no-pager"], env=ENVIRONMENT).returncode
    state = lifecycle()
    if args.action == "preview" or not args.execute:
        receipt, info, version, _ = preflight(setup, state)
        print(f"Read-only preflight: {receipt['release']}; schema {version}.")
        print(f"Managed Trash with verified resources already 30 days old: {eligible_managed_trash()}. Releases with automatic retention will permanently clean these after startup; backups/snapshots are not purged.")
        print("Update: checkout build -> stop only Photos -> catalog-only PostgreSQL checkpoint -> activate -> migrate -> start/readiness.")
        print("No git pull/build, service changes, checkpoint or migration performed by this preview. Update checkpoints never copy originals, source trees, Trash or previews; they are not media backups.")
        return 0
    if args.action in ("update", "rollback"):
        preflight(setup, state)  # transition repeats this under lock.
    print("External original/source writers must already be stopped. This command stops only Photos, not other applications.")
    deploy.DIAGNOSTICS = True
    os.umask(0o022)
    fd = os.open(deploy.STORAGE / "deployment.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = lifecycle()  # Re-read after acquiring the cross-checkout deployment lock.
        if args.action == "recover":
            recover(state, setup)
        else:
            transition(args, setup, user, state)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (Refused, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print("Photos management stopped: " + (str(error) if isinstance(error, Refused) else type(error).__name__), file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print("\nInterrupted. Inspect make status before recovery; do not delete deployment state.", file=sys.stderr)
        sys.exit(130)
