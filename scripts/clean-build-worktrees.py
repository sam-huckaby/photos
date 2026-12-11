#!/usr/bin/env python3
"""Explicit cleanup of verified disposable worktrees left by the OLD Photos updater."""
import fcntl
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
WRAPPERS = {"deploy/media-sandbox/ffmpeg", "deploy/media-sandbox/ffprobe", "deploy/visual-sandbox-python"}


def git(*args, cwd=None):
    return subprocess.run(["git", *args], cwd=cwd or ROOT, check=True, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout


def common(directory):
    return (directory / git("rev-parse", "--git-common-dir", cwd=directory).strip()).resolve()


def inventory(directory):
    result = {}
    for path in [directory, *directory.rglob("*")]:
        info = path.lstat()
        if info.st_uid != os.getuid() or not (stat.S_ISREG(info.st_mode) or
                stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)):
            raise RuntimeError("Foreign-owned or special files; retained")
        if stat.S_ISDIR(info.st_mode) and not info.st_mode & stat.S_IWUSR:
            raise RuntimeError("Nonwritable directory; retained")
        result[str(path)] = (info.st_mode, info.st_uid, info.st_size, info.st_mtime_ns,
                             os.readlink(path) if path.is_symlink() else None)
    return result


def generated(name):
    return (name in {"release.json", "bin/photos"} or
            name.startswith(("target/", "web/node_modules/", "web/dist/")) or
            (name.startswith("web/") and name.endswith(".tsbuildinfo")))


def cleanup(directory):
    if (directory.parent != ROOT.parent or
            not re.fullmatch(r"\.photos-build-[A-Za-z0-9_-]+", directory.name) or
            directory.is_symlink() or directory.resolve() != directory):
        raise RuntimeError("Not a canonical disposable Photos build path")
    baseline = inventory(directory)
    if common(directory) != common(ROOT):
        raise RuntimeError("Worktree belongs to a different repository")
    # Source content and staging must be unchanged; permit only known wrapper chmods.
    git("-c", "core.filemode=false", "diff", "--exit-code", cwd=directory)
    git("diff", "--cached", "--exit-code", cwd=directory)
    changed = set(git("diff", "--name-only", "-z", cwd=directory).split("\0")) - {""}
    if not changed <= WRAPPERS:
        raise RuntimeError("Unexpected tracked changes; retained")
    for args in (("ls-files", "--others", "--exclude-standard", "-z"),
                 ("ls-files", "--others", "--ignored", "--exclude-standard", "-z")):
        if not all(generated(name) for name in git(*args, cwd=directory).split("\0") if name):
            raise RuntimeError("Unexpected generated/untracked files; retained")
    records = git("worktree", "list", "--porcelain", "-z").split("\0\0")
    if not any(f"worktree {directory}" in record.split("\0") and "detached" in record.split("\0")
               for record in records):
        raise RuntimeError("Worktree is not registered and detached; retained")
    if inventory(directory) != baseline:
        raise RuntimeError("Files changed during inspection; retained")
    git("worktree", "remove", "--force", "--", str(directory))


def main():
    if os.geteuid() == 0:
        raise RuntimeError("Run cleanup as your normal user, never sudo")
    with (common(ROOT) / "photos-manage.lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        paths = [Path(field[len("worktree "):]) for field in
                 git("worktree", "list", "--porcelain", "-z").split("\0")
                 if field.startswith("worktree ")]
        failed = False
        for directory in paths:
            if directory.parent != ROOT.parent or not directory.name.startswith(".photos-build-"):
                continue
            try:
                cleanup(directory)
                print("Removed verified old build worktree: " + str(directory))
            except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                failed = True
                print(f"Retained {directory}: {type(error).__name__}: inspect ownership/files", file=sys.stderr)
        return int(failed)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        raise SystemExit("Photos build cleanup stopped: " + type(error).__name__)
