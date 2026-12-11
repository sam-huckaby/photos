#!/usr/bin/env python3
"""Explicit make publish: portable tests, reviewed source-only commit and push."""
import fcntl
import fnmatch
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
EXACT = {
    "Makefile", ".gitignore", "AGENTS.md", "README.md", "Cargo.toml", "Cargo.lock", "server/Cargo.toml",
    "web/package.json", "web/package-lock.json", "web/index.html", "web/tsconfig.json", "web/tsconfig.app.json",
    "web/tsconfig.node.json", "web/vite.config.ts", "web/vitest.config.ts", "web/playwright.config.ts",
    "deploy/photos.service.example", "deploy/photos.env.example", "deploy/nginx.conf.example",
    "deploy/server-config.example.json", "deploy/visual-sandbox.json.example",
    "deploy/media-sandbox/ffmpeg", "deploy/media-sandbox/ffprobe", "deploy/visual-sandbox-python",
    "scripts/visual-worker-requirements.txt", "docs/dependencies.json", "docs/openapi.json",
    "ios/Package.swift", "ios/Photos/Info.plist", "android/gradlew", "android/gradlew.bat",
    "android/gradle/wrapper/gradle-wrapper.jar", "android/gradle/wrapper/gradle-wrapper.properties",
    "android/gradle.properties", "android/settings.gradle.kts", "android/build.gradle.kts",
    "android/app/build.gradle.kts",
}
PATTERNS = (
    "server/src/*.rs", "server/tests/*.rs", "server/pg_migrations/*.sql",
    "scripts/*.py", "scripts/*.sh", "docs/*.md",
    "web/src/*.ts", "web/src/*.tsx", "web/src/*.css", "web/src/*.svg",
    "web/public/*.svg", "web/e2e/*.ts",
    "ios/Photos/*.swift", "ios/Tests/*.swift", "ios/*.xcodeproj/project.pbxproj",
    "android/app/src/*.kt", "android/app/src/*.xml",
)


def allowed(name):
    path = Path(name)
    if any(ord(char) < 32 for char in name) or path.is_absolute() or ".." in path.parts or any(part in (".git", "node_modules", "build") for part in path.parts):
        return False
    if any(part.startswith(".env") or ".local." in part for part in path.parts):
        return False
    return name in EXACT or any(fnmatch.fnmatchcase(name, pattern) for pattern in PATTERNS)


def git(*args, capture=True):
    result = subprocess.run(["git", *args], cwd=ROOT, check=True,
                            stdout=subprocess.PIPE if capture else None)
    return result.stdout or b""


def changes():
    paths = sorted(set(git("ls-files", "--modified", "--deleted", "--others", "--exclude-standard", "-z").decode().split("\0")) - {""})
    snapshot = {}
    for name in paths:
        if not allowed(name):
            raise RuntimeError("Unrecognized changed file; review/commit separately: " + name)
        path = ROOT / name
        if path.is_symlink() or (path.exists() and path.resolve() != path):
            raise RuntimeError("Symlinked source refused: " + name)
        if path.exists():
            if not path.is_file():
                raise RuntimeError("Non-file source change refused")
            snapshot[name] = (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mode & 0o111)
        else:
            snapshot[name] = None
    return paths, snapshot


def main():
    message = os.environ.get("MESSAGE", "")
    if not message.strip() or os.geteuid() == 0:
        raise RuntimeError('Use make publish MESSAGE="Description" as your normal user')
    branch = git("symbolic-ref", "--quiet", "--short", "HEAD").decode().strip()
    git("rev-parse", "--verify", "@{upstream}")
    remote = git("config", "--get", f"branch.{branch}.remote").decode().strip()
    destination = git("config", "--get", f"branch.{branch}.merge").decode().strip()
    if not re.fullmatch("[A-Za-z0-9_][A-Za-z0-9_.-]*", remote) or remote == "." or not destination.startswith("refs/heads/"):
        raise RuntimeError("Configure a named remote branch upstream")
    git("check-ref-format", destination)
    git("diff", "--cached", "--quiet")
    common = Path(git("rev-parse", "--git-common-dir").decode().strip())
    if not common.is_absolute():
        common = ROOT / common
    with (common / "photos-manage.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        original_head = git("rev-parse", "HEAD")
        paths, before = changes()
        git("diff", "--stat", capture=False)
        subprocess.run(["bash", "scripts/build.sh"], cwd=ROOT, check=True)
        after_paths, after = changes()
        if paths != after_paths or before != after or git("rev-parse", "HEAD") != original_head:
            raise RuntimeError("Source changed during validation; review before publishing")
        git("diff", "--cached", "--quiet")
        if paths:
            git("add", "--", *paths, capture=False)
            git("commit", "--only", "-m", message, "--", *paths, capture=False)
        else:
            print("No uncommitted source changes; pushing existing commits after successful tests.")
        git("push", "--", remote, "HEAD:" + destination, capture=False)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        raise SystemExit("Photos publish stopped: " + str(error))
