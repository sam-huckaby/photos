#!/usr/bin/env python3
"""Prepare only demo copies + an isolated Ubuntu PostgreSQL/pgvector pilot.

Default: local plan only. --execute requires typed confirmation, SSH and sudo.
No nginx/tunnel/Photos service changes. Nothing reads /mnt/Media.
"""
import argparse
import datetime
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import secrets
import shlex
import subprocess
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
MEDIA = ROOT / "demo-media"
INSTALLER = ROOT / "scripts/server-pilot-install.py"
OUTPUT = ROOT / "data/server-pilot"
ALLOWED = {".jpg", ".jpeg", ".heic", ".heif", ".png", ".mp4", ".mov"}

spec = importlib.util.spec_from_file_location("inventory", ROOT / "scripts/server-inventory.py")
inventory = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inventory)

# Executed unprivileged over SSH stdin. Only this private staging directory is
# written before the explicit, separate sudo installation session.
BOOTSTRAP = r'''
import hashlib,json,os,shutil,sys,tarfile,tempfile
from pathlib import Path
size=int(sys.argv[1]); expected=sys.argv[2]; installer_hash=sys.argv[3]
assert 0<size<1100*1024**2
base=Path.home()/".cache/photos-pilot-setup"
base.mkdir(mode=0o700,parents=True,exist_ok=True)
assert base.resolve()==base and base.stat().st_uid==os.getuid() and not base.stat().st_mode&0o077
assert shutil.disk_usage(base).free>size+1024**3
stage=Path(tempfile.mkdtemp(prefix="stage-",dir=base))
archive=stage/"bundle.tar"; digest=hashlib.sha256()
with archive.open("xb") as output:
 os.chmod(archive,0o600)
 remaining=size
 while remaining:
  block=sys.stdin.buffer.read(min(1024*1024,remaining))
  if not block: raise RuntimeError("Incomplete upload")
  output.write(block);digest.update(block);remaining-=len(block)
 if sys.stdin.buffer.read(1):raise RuntimeError("Unexpected upload bytes")
 output.flush();os.fsync(output.fileno())
assert digest.hexdigest()==expected
with tarfile.open(archive,"r") as bundle:
 members=bundle.getmembers()
 assert len(members)==len({m.name for m in members}) and all(m.isfile() for m in members)
 member=bundle.getmember("install-pilot.py")
 assert member.size<256*1024
 content=bundle.extractfile(member).read()
 assert hashlib.sha256(content).hexdigest()==installer_hash
 with (stage/"install-pilot.py").open("xb") as output:
  output.write(content);output.flush();os.fsync(output.fileno())
 os.chmod(stage/"install-pilot.py",0o600)
print("PHOTOS_PILOT_STAGE "+json.dumps({"path":str(stage)}),flush=True)
'''


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fixture_manifest(directory=MEDIA):
    if directory.is_symlink():
        raise ValueError("demo-media must be the local copies directory, not a symlink to original media")
    directory = directory.resolve()
    entries = []
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            raise ValueError("Demo directory contains a symlink; refusing to follow or upload it")
        if path.is_dir():
            continue
        if path.name == ".DS_Store":
            continue
        if not path.is_file() or path.suffix.lower() not in ALLOWED:
            raise ValueError("Unexpected file in demo-media; review it rather than uploading it")
        entries.append({"path": path.relative_to(directory).as_posix(),
                        "size": path.stat().st_size, "sha256": digest(path)})
    total = sum(file["size"] for file in entries)
    if len(entries) != 37 or not 0 < total <= 1024**3:
        raise ValueError("Expected the 37 existing private demo fixtures (at most 1 GiB)")
    return {"format": "photos-pilot-fixtures-v1", "bytes": total, "files": entries}


def create_bundle(manifest, directory=MEDIA, installer=INSTALLER, output=None):
    output = output or OUTPUT / ("pilot-" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                                + "-" + secrets.token_hex(3) + ".tar")
    if not output.resolve().is_relative_to((ROOT / "data").resolve()):
        raise ValueError("Private bundles must stay under ignored data/")
    output.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    if output.parent.stat().st_mode & 0o077:
        raise ValueError("Bundle directory must be private; use a new directory or chmod 700")
    with open(output, "xb", opener=lambda path, flags: os.open(path, flags, 0o600)) as stream:
        with tarfile.open(fileobj=stream, mode="w") as archive:
            for name, data in [("manifest.json", (json.dumps(manifest, sort_keys=True) + "\n").encode()),
                               ("install-pilot.py", installer.read_bytes())]:
                member = tarfile.TarInfo(name)
                member.size = len(data)
                member.mode = 0o600
                archive.addfile(member, io.BytesIO(data))
            for file in manifest["files"]:
                path = directory / file["path"]
                if digest(path) != file["sha256"]:
                    raise ValueError("Demo fixture changed while preparing the bundle")
                member = tarfile.TarInfo("media/" + file["path"])
                member.size = file["size"]
                member.mode = 0o600
                with path.open("rb") as source:
                    archive.addfile(member, source)
        stream.flush()
        os.fsync(stream.fileno())
    return output


def ssh(host, port, remote, tty=False):
    command = inventory.ssh_command(host, port)
    command[1] = "-tt" if tty else "-T"
    command[-1] = remote
    return command


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", nargs="?", help="SSH alias or user@Ubuntu-server")
    parser.add_argument("--port", type=int)
    parser.add_argument("--reserve-gib", type=int, default=50)
    parser.add_argument("--resume", action="store_true", help="Explicitly resume an incomplete, matching marked setup")
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    host = inventory.validate_host(args.host or input("SSH server (user@hostname or alias): ").strip())
    inventory.ssh_command(host, args.port)  # Validate the port before touching anything.
    if not 1 <= args.reserve_gib <= 1024:
        parser.error("Reserve must be 1–1024 GiB")
    manifest = fixture_manifest()
    print(f"Pilot plan: {len(manifest['files'])} demo files, {manifest['bytes']/1024**2:.1f} MiB")
    print("Server destination: /var/lib/photos-pilot/demo-media (ext4 required)")
    print("Create a dedicated nologin photos account and private pilot state/cache/originals directories.")
    print("Install PostgreSQL 18 + matching pgvector from configured Ubuntu repositories only.")
    print("Refresh apt indexes, but refuse package upgrade/removal plans and never add repositories.")
    print("Create only the marked 18/photos_pilot cluster, loopback port 55432, and photos_pilot role/database.")
    print("PostgreSQL packages may also create/start their standard default main cluster; existing clusters are never stopped or reconfigured.")
    print("Keep generated credentials root-only in /etc/photos-pilot.env; never print/download the password.")
    print("No changes to /mnt/Media, nginx, tunnel routes, or a Photos systemd service.")
    print(f"Ext4 free-space reserve: {args.reserve_gib} GiB. Resume requested: {args.resume}")
    if not args.execute:
        print("\nPLAN ONLY — no SSH connection or server changes. Rerun with --execute when ready.")
        return 0
    if not sys.stdin.isatty():
        parser.error("--execute requires an interactive terminal for confirmation/SSH/sudo")
    phrase = "RESUME PHOTOS PILOT" if args.resume else "SET UP PHOTOS PILOT"
    if input(f"\nType {phrase} to proceed: ").strip() != phrase:
        print("Cancelled. No connection made.")
        return 0
    bundle = create_bundle(manifest)
    checksum = digest(bundle)
    remote = shlex.join(["/usr/bin/python3", "-I", "-c", BOOTSTRAP, str(bundle.stat().st_size),
                         checksum, digest(INSTALLER)])
    print("Uploading verified private fixtures over SSH. Authentication is handled by SSH.", flush=True)
    with bundle.open("rb") as stream:
        result = subprocess.run(ssh(host, args.port, remote), stdin=stream, stdout=subprocess.PIPE,
                                text=False, timeout=1800)
    if result.returncode != 0:
        raise RuntimeError("Upload failed. No privileged installer was run; private staging may remain")
    stages = [line[len("PHOTOS_PILOT_STAGE "):] for line in result.stdout.decode().splitlines()
              if line.startswith("PHOTOS_PILOT_STAGE ")]
    if len(stages) != 1:
        raise RuntimeError("No unambiguous staging receipt; installer was not run")
    stage = json.loads(stages[0])["path"]
    if not stage.startswith("/") or any(part in (".", "..") for part in Path(stage).parts):
        raise ValueError("Unexpected remote staging path")
    command = ["sudo", "--", "/usr/bin/python3", "-I", stage + "/install-pilot.py",
               "--bundle", stage + "/bundle.tar", "--sha256", checksum,
               "--reserve-gib", str(args.reserve_gib), "--execute"]
    if args.resume:
        command.append("--resume")
    print("Opening a separate SSH terminal for sudo. This may prompt for SSH authentication again.", flush=True)
    # Inherit the terminal: sudo's password prompt must remain visible. Neither
    # password nor terminal transcript is captured in a report.
    installed = subprocess.run(ssh(host, args.port, shlex.join(command), tty=True))
    receipt = {"format": "photos-pilot-client-receipt-v1", "host": host, "bundle": str(bundle),
               "sha256": checksum, "remote_stage": stage, "installer_exit": installed.returncode,
               "complete": installed.returncode == 0, "credentials_downloaded": False}
    path = bundle.with_suffix(".receipt.json")
    with open(path, "x", opener=lambda name, flags: os.open(name, flags, 0o600)) as output:
        json.dump(receipt, output, indent=2)
    print(f"\nPrivate local receipt: {path}")
    print(f"Private temporary staging remains on the server: {stage}")
    print("The fixture archive contains personal demo copies. Keep it private; review/remove only these exact staging files after success.")
    if installed.returncode:
        print("Setup was incomplete. Nothing was automatically rolled back or deleted. Inspect setup-state.json before using --resume.")
    return 0 if installed.returncode == 0 else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError, EOFError) as error:
        print("Pilot setup stopped: " + str(error), file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print("\nCancelled. If the remote installer had begun, review its saved setup state; no automatic rollback was attempted.", file=sys.stderr)
        sys.exit(130)
