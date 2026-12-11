#!/usr/bin/env python3
"""Private source/web bundles and guarded Linux release staging/activation.

No SSH, uploads, systemctl, migrations or service starts. Model/data/credentials
are excluded by an allowlist. SHA-256 inventories are not signatures.
"""
import argparse
import fcntl
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import re
import shutil
import struct
import subprocess
import tarfile
import time
import urllib.parse

ROOT=Path(__file__).resolve().parents[1]
PREFIXES=["server/src/","server/pg_migrations/","web/dist/"]
EXACT={"Cargo.toml","Cargo.lock","server/Cargo.toml","README.md","Makefile","bin/photos",
        "scripts/release.py","scripts/build-linux.sh","scripts/health_check.py",
        "scripts/deploy-server.py","docs/server-deployment.md",
         "scripts/manage-server.py","scripts/manage.sh","scripts/checkout-update.py",
         "scripts/clean-build-worktrees.py",
         "scripts/build.sh","scripts/publish.py","docs/make-workflow.md",
         "docs/library-deletion.md",
        "scripts/migrate-pilot-layout.py","scripts/server-install.py",
        "docs/server-layout-transition.md","docs/server-setup.md",
       "scripts/media_sandbox.py","scripts/visual_sandbox.py","scripts/visual-worker.py","scripts/visual-worker-requirements.txt",
        "deploy/photos.env.example","deploy/photos.service.example","deploy/nginx.conf.example",
        "deploy/server-config.example.json",
       "deploy/media-sandbox/ffmpeg","deploy/media-sandbox/ffprobe",
       "deploy/visual-sandbox-python","deploy/visual-sandbox.json.example",
       "docs/server-handoff.md","docs/operations.md","docs/api.md","docs/openapi.json",
       "docs/acceptance.md","docs/security.md","docs/dependencies.json","docs/visual-search.md","docs/validation.md"}


def allowed(name):
    path=Path(name)
    return not path.is_absolute() and all(p not in ["..","."] for p in path.parts) and (name in EXACT or any(name.startswith(p) for p in PREFIXES))


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()


def files(root):
    paths=[]
    for prefix in PREFIXES:
        directory=root/prefix
        if directory.exists():
            paths.extend(p for p in directory.rglob("*") if p.is_file() or p.is_symlink())
    paths.extend(root/name for name in EXACT if (root/name).exists())
    return sorted(set(paths))


def manifest(root, include_binary=True):
    root=root.resolve()
    entries={}
    for path in files(root):
        if not include_binary and path==root/"bin/photos":
            continue
        if path.resolve()!=path or path.is_symlink():
            raise ValueError("Release refuses symlinked files/parents")
        name=path.relative_to(root).as_posix()
        entries[name]=digest(path)
    for required in ["Cargo.lock","server/src/main.rs","web/dist/index.html","scripts/build-linux.sh"]:
        if required not in entries:raise ValueError("Build the web client and include the complete server source first")
    schema=max(int(p.name.split("_")[0]) for p in (root/"server/pg_migrations").glob("*.sql"))
    target="source"
    if "bin/photos" in entries:
        with (root/"bin/photos").open("rb") as stream:header=stream.read(64)
        if len(header)<64 or header[:6]!=b"\x7fELF\x02\x01":raise ValueError("Expected a Linux ELF64 binary, not a macOS binary")
        machine=struct.unpack("<H",header[18:20])[0]
        target={62:"x86_64-linux",183:"aarch64-linux"}.get(machine)
        if not target:raise ValueError("Unsupported Linux architecture")
    fingerprint=hashlib.sha256(json.dumps(entries,sort_keys=True).encode()).hexdigest()
    return {"format":"photos-release-v1","id":"photos-"+fingerprint[:20],
            "target":target,"schema_version":schema,"files":entries}


def verify(root, linux=False):
    root=root.resolve()
    declared=json.loads((root/"release.json").read_text())
    for name,expected in declared["files"].items():
        if not allowed(name):raise ValueError("Release contains a disallowed path")
        path=root/name
        if path.resolve()!=path or path.is_symlink() or digest(path)!=expected:raise ValueError("Release integrity check failed")
    actual=manifest(root)
    if actual!=declared:raise ValueError("Release inventory/metadata differs")
    if linux and actual["target"] not in ["x86_64-linux","aarch64-linux"]:raise ValueError("A source bundle is not a deployable Linux binary")
    return actual


def package(root, output):
    # Source/web only. Never accidentally include a previously built host binary.
    info=manifest(root,include_binary=False)
    output.parent.mkdir(parents=True,exist_ok=True)
    with output.open("xb") as raw:
        with gzip.GzipFile(filename="",fileobj=raw,mode="wb",mtime=0) as compressed:
            with tarfile.open(fileobj=compressed,mode="w") as archive:
                content={name:(root/name).read_bytes() for name in info["files"]}
                content["release.json"]=(json.dumps(info,indent=2)+"\n").encode()
                for name,data in sorted(content.items()):
                    entry=tarfile.TarInfo(info["id"]+"/"+name)
                    entry.size=len(data)
                    entry.mode=0o755 if name in ["scripts/build-linux.sh","deploy/media-sandbox/ffmpeg","deploy/media-sandbox/ffprobe","deploy/visual-sandbox-python"] else 0o644
                    archive.addfile(entry,io.BytesIO(data))
    return info


def stage(root, prefix):
    info=verify(root,linux=True)
    destination=prefix/"releases"/info["id"]
    destination.mkdir(parents=True,exist_ok=False)
    for name in [*info["files"],"release.json"]:
        path=destination/name
        path.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(root/name,path)
        path.chmod(0o755 if name in ["bin/photos","scripts/build-linux.sh","deploy/media-sandbox/ffmpeg","deploy/media-sandbox/ffprobe","deploy/visual-sandbox-python"] else 0o644)
    verify(destination,linux=True)
    return destination


def current_schema():
    url=urllib.parse.urlsplit(os.environ["PHOTOS_DATABASE_URL"])
    schema=os.environ.get("PHOTOS_DATABASE_SCHEMA","photos")
    if url.scheme not in ["postgres","postgresql"] or not re.fullmatch("[a-z0-9_]{1,60}",schema):
        raise ValueError("Invalid database configuration")
    env=os.environ|{"PGHOST":url.hostname or "127.0.0.1","PGPORT":str(url.port or 5432),
        "PGUSER":urllib.parse.unquote(url.username or ""),"PGPASSWORD":urllib.parse.unquote(url.password or ""),
        "PGDATABASE":url.path.lstrip("/")}
    for key,value in urllib.parse.parse_qsl(url.query):
        if key in ["sslmode","sslrootcert"]:env[{"sslmode":"PGSSLMODE","sslrootcert":"PGSSLROOTCERT"}[key]]=value
    binary=str(Path(os.environ["PHOTOS_PG_BIN"])/"psql") if os.environ.get("PHOTOS_PG_BIN") else "psql"
    result=subprocess.run([binary,"-XAt","-v","ON_ERROR_STOP=1","-c",f'SELECT max(version) FROM "{schema}"._sqlx_migrations'],
                          env=env,check=True,capture_output=True,text=True,timeout=15)
    return schema,int(result.stdout.strip())


def activate(prefix, release_id, state, backup):
    if not re.fullmatch("photos-[a-f0-9]{20}",release_id):raise ValueError("Invalid release identifier")
    directory=prefix/"releases"/release_id
    info=verify(directory,linux=True)
    expected={"x86_64":"x86_64-linux","aarch64":"aarch64-linux"}.get(platform.machine())
    if platform.system()!="Linux" or info["target"]!=expected:raise ValueError("Activate only on the matching Linux host")
    with (state/"process.lock").open("r+") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        schema,version=current_schema()
        if info["schema_version"]<version:raise ValueError("Rollback blocked: binary predates the database schema; restore matching backup to empty storage first")
        snapshot=json.loads((backup/"manifest.json").read_text())
        if (backup/"COMPLETE").read_text()!="full" or snapshot.get("migration_version")!=version or snapshot.get("database_schema")!=schema:
            raise ValueError("A complete full snapshot of the current schema is required")
        if not 0<=time.time()-snapshot.get("created_at",0)<=86400:raise ValueError("Take a fresh pre-upgrade snapshot (within 24 hours)")
        for filename,key in [("catalog.jsonl","catalog_sha256"),("photos.dump","dump_sha256")]:
            if snapshot.get(key)!=digest(backup/filename):raise ValueError("Pre-upgrade snapshot metadata integrity failed")
        link=prefix/"current"
        if link.exists() and not link.is_symlink():raise ValueError("Refusing to replace a real current directory")
        temporary=prefix/(".current-"+os.urandom(8).hex())
        temporary.symlink_to(directory)
        temporary.replace(link)
        fd=os.open(prefix,os.O_RDONLY)
        try:os.fsync(fd)
        finally:os.close(fd)
    return directory


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    commands=parser.add_subparsers(dest="action",required=True)
    pack=commands.add_parser("package");pack.add_argument("--output",type=Path,required=True)
    for name in ["verify","seal","stage"]:
        p=commands.add_parser(name);p.add_argument("directory",type=Path)
        if name=="verify":p.add_argument("--linux",action="store_true")
        else:p.add_argument("--execute",action="store_true")
        if name=="stage":p.add_argument("--prefix",type=Path,default=Path("/opt/photos"))
    p=commands.add_parser("activate")
    p.add_argument("release");p.add_argument("--prefix",type=Path,default=Path("/opt/photos"))
    p.add_argument("--state",type=Path,required=True);p.add_argument("--backup",type=Path,required=True);p.add_argument("--execute",action="store_true")
    args=parser.parse_args()
    if args.action in ["seal","stage","activate"] and not args.execute:parser.error("Review paths, stop the service, then pass --execute")
    if args.action=="package":
        if not args.output.resolve().is_relative_to((ROOT/"data").resolve()):parser.error("Local bundles belong under ignored data/")
        print(json.dumps(package(ROOT,args.output)))
    elif args.action=="verify":print(json.dumps(verify(args.directory,args.linux)))
    elif args.action=="seal":
        (args.directory/"release.json").write_text(json.dumps(manifest(args.directory),indent=2)+"\n")
    elif args.action=="stage":print(stage(args.directory,args.prefix.resolve()))
    else:print(activate(args.prefix.resolve(),args.release,args.state,args.backup))


if __name__=="__main__":
    try:main()
    except (OSError,ValueError,KeyError,subprocess.SubprocessError) as error:
        # Never print subprocess environment/database URLs or private token values.
        raise SystemExit("Release operation refused: "+type(error).__name__+"; verify configuration, snapshot, schema and paths")
