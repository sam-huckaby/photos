#!/usr/bin/env python3
"""Build a server revision as the normal user; never force-clean unknown work."""
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
WRAPPERS = {"deploy/media-sandbox/ffmpeg", "deploy/media-sandbox/ffprobe", "deploy/visual-sandbox-python"}


def git(*args, cwd=None, capture=True):
    return subprocess.run(["git", *args], cwd=cwd or ROOT, check=True, text=True,
                          stdout=subprocess.PIPE if capture else None).stdout


def inventory(directory):
    result = {}
    for path in directory.rglob("*"):
        info = path.lstat()
        if info.st_uid != os.getuid() or (stat.S_ISDIR(info.st_mode) and not info.st_mode & stat.S_IWUSR):
            raise RuntimeError("Worktree contains foreign-owned or nonwritable directories; retained for review")
        require_type = stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
        if not require_type:
            raise RuntimeError("Special file in build worktree; retained for review")
        result[path.relative_to(directory).as_posix()] = (
            info.st_mode, info.st_uid, info.st_gid, info.st_size, info.st_mtime_ns,
            os.readlink(path) if path.is_symlink() else None,
        )
    return result


def generated(path):
    return (path in {"release.json", "bin/photos"}
            or path.startswith(("target/", "web/node_modules/", "web/dist/"))
            or (path.startswith("web/") and path.endswith(".tsbuildinfo")))


def validate_outputs(directory):
    subprocess.run(["git", "-c", "core.filemode=false", "diff", "--exit-code"], cwd=directory, check=True)
    subprocess.run(["git", "diff", "--cached", "--exit-code"], cwd=directory, check=True)
    changed = set(git("diff", "--name-only", "-z", cwd=directory).split("\0")) - {""}
    if not changed <= WRAPPERS:
        raise RuntimeError("Unexpected tracked worktree changes; retained")
    for args in (("ls-files", "--others", "--exclude-standard", "-z"),
                 ("ls-files", "--others", "--ignored", "--exclude-standard", "-z")):
        paths = set(git(*args, cwd=directory).split("\0")) - {""}
        if not all(generated(path) for path in paths):
            raise RuntimeError("Unexpected untracked/ignored files; retained")


def safe_cleanup(directory, baseline):
    if directory.parent != ROOT.parent or not directory.name.startswith(".photos-build-"):
        raise RuntimeError("Unexpected worktree cleanup path")
    if inventory(directory) != baseline:
        raise RuntimeError("Build worktree changed after validation; retained instead of deleting user work")
    validate_outputs(directory)
    registered = git("worktree", "list", "--porcelain")
    if f"worktree {directory}\n" not in registered:
        raise RuntimeError("Worktree registration changed; directory retained")
    git("worktree", "remove", "--force", "--", str(directory), capture=False)


def main():
    if sys.platform != "linux" or os.geteuid() == 0:
        raise RuntimeError("Run make update on Linux as your normal user")
    if git("status", "--porcelain", "--untracked-files=all").strip():
        raise RuntimeError("Checkout is not clean")
    revision = git("rev-parse", "HEAD").strip()
    directory = Path(tempfile.mkdtemp(prefix=".photos-build-", dir=ROOT.parent)).resolve()
    git("worktree", "add", "--detach", str(directory), revision, capture=False)
    print("Disposable Photos build: " + str(directory), flush=True)
    env = os.environ | {"CARGO_BUILD_JOBS": os.environ.get("CARGO_BUILD_JOBS") or "2",
                        "CARGO_TARGET_DIR": str(directory / "target"),
                        "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        # Build/test the newly pulled revision with bounded compilation concurrency.
        subprocess.run(["nice", "-n", "10", "bash", "scripts/build.sh"], cwd=directory, env=env, check=True)
        subprocess.run(["python3", "-B", "scripts/release.py", "seal", ".", "--execute"], cwd=directory, env=env, check=True)
        subprocess.run(["nice", "-n", "10", "bash", "scripts/build-linux.sh"], cwd=directory, env=env, check=True)
        validate_outputs(directory)  # Reject build-introduced source changes BEFORE privileged deployment.
        baseline = inventory(directory)
        if git("rev-parse", "HEAD").strip() != revision or git("status", "--porcelain", "--untracked-files=all").strip():
            raise RuntimeError("Main checkout changed during build; deployment not attempted")
        subprocess.run(["sudo", "/usr/bin/python3", "-B", "-I", str(directory / "scripts/manage-server.py"),
                        "update", "--release", str(directory), "--revision", revision,
                        "--backup-timeout", os.environ.get("PHOTOS_BACKUP_TIMEOUT") or "3600",
                        "--execute"], check=True)
    except BaseException:
        print("Build/deployment failed or interrupted. Worktree retained: " + str(directory), file=sys.stderr)
        raise
    try:
        safe_cleanup(directory, baseline)
        print("Validated temporary build worktree removed.")
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print("Deployment succeeded, but cleanup was withheld: " + str(error), file=sys.stderr)
        print("Inspect retained worktree: " + str(directory), file=sys.stderr)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        raise SystemExit("Photos update stopped: " + str(error))
