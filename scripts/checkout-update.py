#!/usr/bin/env python3
"""Reuse checkout build caches; package only allowlisted files into one owned staging directory."""
import importlib.util
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("photos_checkout_release", Path(__file__).with_name("release.py"))
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)
MARKER = ".photos-staging.json"
EXECUTABLES = {"bin/photos", "scripts/build-linux.sh", "deploy/media-sandbox/ffmpeg",
               "deploy/media-sandbox/ffprobe", "deploy/visual-sandbox-python"}


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, check=True, text=True,
                          stdout=subprocess.PIPE).stdout


def clean(revision=None):
    if git("status", "--porcelain", "--untracked-files=all").strip():
        raise RuntimeError("Checkout has source changes; preserved, deployment not attempted")
    if revision is not None and git("rev-parse", "HEAD").strip() != revision:
        raise RuntimeError("Checkout revision changed during build; deployment not attempted")


def owned(path):
    info = path.lstat()
    if info.st_uid != os.getuid() or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
        raise RuntimeError("Staging contains a symlink, special file or foreign-owned path; preserved")


def clear_staging(directory):
    """Remove only files authenticated by this staging directory's receipt."""
    if not directory.exists() and not directory.is_symlink():
        return
    owned(directory)
    marker = directory / MARKER
    owned(marker)
    receipt = json.loads(marker.read_text())
    if receipt.get("format") != "photos-build-staging-v1":
        raise RuntimeError("Unknown staging receipt; preserved")
    entries = receipt["files"]
    if not isinstance(entries, dict) or any(
            not (release.allowed(name) or name == "release.json") for name in entries):
        raise RuntimeError("Invalid staging inventory; preserved")
    directories = {parent.as_posix() for name in entries for parent in Path(name).parents
                   if parent != Path(".")}
    paths = list(directory.rglob("*"))
    for path in paths:
        owned(path)
        name = path.relative_to(directory).as_posix()
        if path.is_dir():
            if name not in directories:
                raise RuntimeError("Unexpected staging directory; preserved")
        elif name != MARKER and (name not in entries or release.digest(path) != entries[name]):
            raise RuntimeError("Changed/unexpected staging file; preserved")
    # All checks precede deletion; never recurse through an unchecked directory.
    for path in sorted(paths, key=lambda p: len(p.parts), reverse=True):
        if path == marker:
            continue
        path.rmdir() if path.is_dir() else path.unlink()
    marker.unlink()
    directory.rmdir()


def stage_checkout(directory, binary):
    if directory != ROOT / "build/photos-release" or directory.parent.resolve() != directory.parent:
        raise RuntimeError("Unexpected or symlinked staging parent")
    clear_staging(directory)
    info = release.manifest(ROOT, include_binary=False)
    entries = dict(info["files"])
    entries["bin/photos"] = release.digest(binary)
    directory.mkdir(parents=True)
    marker = directory / MARKER
    def receipt():
        marker.write_text(json.dumps({"format": "photos-build-staging-v1", "files": entries}) + "\n")
    receipt()  # A partial copy remains bounded to this one directory and can be checked on retry.
    for name in entries:
        source = binary if name == "bin/photos" else ROOT / name
        target = directory / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        target.chmod(0o755 if name in EXECUTABLES else 0o644)
        if release.digest(target) != entries[name]:
            raise RuntimeError("Source changed during release packaging; deployment not attempted")
    content = json.dumps(release.manifest(directory), indent=2) + "\n"
    entries["release.json"] = hashlib.sha256(content.encode()).hexdigest()
    receipt()
    (directory / "release.json").write_text(content)
    release.verify(directory, linux=True)


def main():
    if sys.platform != "linux" or os.geteuid() == 0:
        raise RuntimeError("Run make update on Linux as your normal user")
    clean()
    revision = git("rev-parse", "HEAD").strip()
    directory = ROOT / "build/photos-release"
    # Reuse exactly one checkout-local Cargo cache, independent of inherited overrides.
    env = os.environ | {"CARGO_BUILD_JOBS": os.environ.get("CARGO_BUILD_JOBS") or "2",
                        "CARGO_TARGET_DIR": str(ROOT / "target"), "PYTHONDONTWRITEBYTECODE": "1"}
    version = subprocess.run(["rustc", "--version"], env=env, check=True, capture_output=True, text=True).stdout
    if not version.startswith("rustc 1.100.1 "):
        raise RuntimeError("Use the tested Rust 1.100.1 toolchain (operator installation required)")
    subprocess.run(["nice", "-n", "10", "bash", "scripts/build.sh"], cwd=ROOT, env=env, check=True)
    clean(revision)
    stage_checkout(directory, ROOT / "target/release/photos")
    clean(revision)
    subprocess.run(["sudo", "/usr/bin/python3", "-B", "-I", str(ROOT / "scripts/manage-server.py"),
                    "update", "--release", str(directory), "--revision", revision,
                    "--backup-timeout", os.environ.get("PHOTOS_BACKUP_TIMEOUT") or "3600",
                    "--execute"], check=True)
    # Keep one verified package for inspection/reuse, never a directory per attempt.
    print("Photos update complete. Build cache and one release package retained; no worktree created.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        raise SystemExit("Photos update stopped: " + str(error))
