#!/usr/bin/env python3
"""Standalone Photos mount/access guard and explicitly requested disposable probe.

No catalog access, permission changes, mount changes or original-file writes.
The service uses check-only mode. --probe touches only a newly created fixture.
"""
import argparse
import base64
import ctypes
import errno
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys


def require(value, message):
    if not value:
        raise RuntimeError(message)


def path_text(value):
    require(isinstance(value, str) and re.fullmatch(r"/[A-Za-z0-9_./-]+", value)
            and str(Path(value)) == value and ".." not in Path(value).parts
            and value != "/", "Root paths must be absolute, without whitespace or config syntax")
    return Path(value)


def validate(entries):
    require(isinstance(entries, list) and len(entries) <= 32, "Invalid source-root inventory")
    paths = []
    for entry in entries:
        require(isinstance(entry, dict) and set(entry) == {"path", "access", "mount", "fstype", "uuid"},
                "Unexpected root settings")
        path = path_text(entry["path"])
        mount = Path(entry["mount"])
        require(str(mount) == "/" or path_text(entry["mount"]) == mount, "Invalid mount target")
        require(path.is_relative_to(mount), "Root must be within its recorded mount")
        require(entry["access"] in ("read-only", "read-write"), "Choose read-only or read-write")
        require(entry["fstype"] in ("ext4", "exfat"), "Only reviewed ext4/exFAT sources are supported")
        require(isinstance(entry["uuid"], str) and re.fullmatch(r"[A-Za-z0-9-]{4,100}", entry["uuid"]),
                "A persistent filesystem UUID is required")
        require(all(not path.is_relative_to(old) and not old.is_relative_to(path) for old in paths),
                "Source roots must not overlap")
        paths.append(path)
    return entries


def mount_info(path, *, allow_bind=False):
    result = subprocess.run(["/usr/bin/findmnt", "--json", "--target", str(path),
                             "--output", "TARGET,FSTYPE,UUID,FSROOT"], check=True,
                            text=True, capture_output=True, timeout=10)
    rows = json.loads(result.stdout)["filesystems"]
    require(len(rows) == 1, "Cannot identify a single source filesystem")
    row = rows[0]
    require(allow_bind or row.get("fsroot") == "/", "Subdirectory bind mounts require separate review; use the direct mounted filesystem path")
    return {"mount": row["target"], "fstype": row["fstype"], "uuid": row.get("uuid")}


def check(entry, *, access_only=False, runtime_device=None):
    path = path_text(entry["path"])
    require(path.is_dir() and path.resolve() == path, "Source missing, not a directory, or symlinked")
    if not access_only:
        actual = mount_info(path, allow_bind=runtime_device is not None)
        if runtime_device is None:
            require(all(actual[k] == entry[k] for k in ("mount", "fstype", "uuid")),
                    "Source mount target/type/UUID changed; fallback filesystem refused")
        else:
            # ProtectSystem/ReadWritePaths create per-path namespace bind mounts,
            # and PrivateDevices can hide UUID discovery. Host code has already
            # checked UUID; prove this runtime namespace sees the SAME device.
            require(path.stat().st_dev == runtime_device and actual["fstype"] == entry["fstype"],
                    "Runtime source device/filesystem differs from the verified host mount")
    with os.scandir(path) as files:
        next(files, None)  # Proves list/traverse access as the runtime photos user.
    require(os.access(path, os.R_OK | os.X_OK), "Photos cannot read/traverse the source")
    if entry["access"] == "read-write":
        require(os.access(path, os.W_OK), "Photos cannot write the source; no chmod/chown will be attempted")


def sync(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def probe(entry, *, runtime_device=None):
    """Validate flush/no-overwrite rename/restore in our own tiny directory only."""
    check(entry, runtime_device=runtime_device)
    require(entry["access"] == "read-write", "Write probe requires explicit read-write approval")
    root = Path(entry["path"])
    fixture = root / (".photos-root-check-" + secrets.token_hex(12))
    contents = {"original.bin": secrets.token_bytes(4096), "collision.bin": b"preserve collision"}
    expected = dict(contents)
    rename = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    require(rename is not None, "Linux renameat2 support is required for the write probe")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int

    def move(source, destination, collision=False):
        result = rename(-100, os.fsencode(fixture / source), -100, os.fsencode(fixture / destination), 1)
        if collision:
            require(result == -1 and ctypes.get_errno() == errno.EEXIST, "Filesystem does not preserve no-overwrite rename")
        else:
            require(result == 0, "Filesystem no-overwrite rename failed")
            expected[destination] = expected.pop(source)
        sync(fixture)

    fixture.mkdir(mode=0o700)  # Exclusive; never reuse a user's directory.
    try:
        identity = fixture.stat()
        for name, data in contents.items():
            with (fixture / name).open("xb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        sync(fixture)
        sync(root)
        move("original.bin", "collision.bin", collision=True)
        move("original.bin", "trash.bin")
        move("trash.bin", "original.bin")
        check(entry, runtime_device=runtime_device)  # Reject an intervening mount substitution too.
        after = fixture.stat()
        require(fixture.resolve() == fixture and (identity.st_dev, identity.st_ino) == (after.st_dev, after.st_ino),
                "Probe directory identity changed; preserved")
        require({p.name for p in fixture.iterdir()} == set(expected), "Unexpected probe files; fixture retained")
        for name, data in expected.items():
            path = fixture / name
            require(not path.is_symlink() and path.is_file() and path.read_bytes() == data,
                    "Probe byte integrity changed; fixture retained")
        for name in expected:
            (fixture / name).unlink()
        fixture.rmdir()
        sync(root)
    except BaseException:
        print("Probe failed; inspect only this disposable fixture: " + str(fixture), file=sys.stderr)
        raise
    print("Verified disposable write/flush/no-overwrite rename/restore probe; fixture removed.")


def encode(entries):
    value = base64.urlsafe_b64encode(json.dumps(validate(entries), separators=(",", ":")).encode()).decode()
    require(len(value) <= 65536, "Root specification too large for the startup guard")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", required=True)
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--pending", type=Path)
    parser.add_argument("--access-only", action="store_true")
    parser.add_argument("--runtime-device", type=int)
    args = parser.parse_args()
    if args.pending is not None:
        require(not args.pending.exists() and not args.pending.is_symlink(),
                "Photos source configuration is interrupted; run make source-recover")
    require(len(args.spec) <= 65536, "Root specification too large")
    entries = validate(json.loads(base64.b64decode(args.spec, altchars=b"-_", validate=True)))
    require(not args.access_only or (not args.probe and args.runtime_device is None), "Access-only checks cannot perform a write probe")
    require(args.runtime_device is None or len(entries) == 1, "Runtime probe checks exactly one approved root")
    require(args.runtime_device is None or args.runtime_device >= 0, "Invalid runtime device identity")
    for entry in entries:
        probe(entry, runtime_device=args.runtime_device) if args.probe else check(entry, access_only=args.access_only, runtime_device=args.runtime_device)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        raise SystemExit("Photos source guard refused: " + (str(error) if isinstance(error, RuntimeError) else type(error).__name__))
