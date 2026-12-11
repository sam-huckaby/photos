#!/usr/bin/env python3
"""Offline full-backup restore. Refuses nonempty destinations and validates every original."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3

def sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()

def restore(backup, state, originals, reserve=50 * 1024**3):
    backup, state, originals = map(lambda p: Path(p).resolve(), (backup, state, originals))
    if (backup / "COMPLETE").read_text() != "full":
        raise ValueError("Requires a complete backup that includes originals")
    if state == originals or state in originals.parents or originals in state.parents:
        raise ValueError("State and originals must be separate directory trees")
    for destination in [state, originals]:
        if destination == backup or backup in destination.parents or destination in backup.parents:
            raise ValueError("Restore destinations must be separate from the backup")
        if destination.exists() and any(destination.iterdir()):
            raise ValueError(f"Refusing nonempty destination: {destination}")
    manifest = json.loads((backup / "originals-manifest.json").read_text())
    copies = {}
    for item in manifest:
        relative = Path(item["relative_path"])
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("Unsafe manifest path")
        source = backup / "originals" / relative
        if source.is_symlink() or not source.resolve().is_relative_to(backup / "originals"):
            raise ValueError("Unsafe source path")
        if source.stat().st_size != item["size"] or sha256(source) != item["sha256"]:
            raise ValueError(f"Backup verification failed: {relative}")
        copies[relative] = item
    state.mkdir(parents=True, exist_ok=True)
    state.chmod(0o700)
    originals.mkdir(parents=True, exist_ok=True)
    total = sum(item["size"] for item in copies.values())
    if shutil.disk_usage(originals).free - total < reserve:
        raise ValueError("Restore would cross the free-space reserve")
    if shutil.disk_usage(state).free - (backup / "photos.sqlite").stat().st_size < reserve:
        raise ValueError("Insufficient space for restored state")
    for relative, item in copies.items():
        target = originals / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(backup / "originals" / relative, target)
        if sha256(target) != item["sha256"]:
            raise ValueError(f"Restored copy differs: {relative}")
    database = state / "photos.sqlite"
    shutil.copy2(backup / "photos.sqlite", database)
    database.chmod(0o600)
    with sqlite3.connect(database) as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Database integrity check failed")
        for item in manifest:
            db.execute("UPDATE resources SET path=? WHERE id=?",
                (str(originals / item["relative_path"]), item["resource_id"]))
        # Preview files were intentionally not backed up; regenerate them.
        db.execute("DELETE FROM previews")
        db.execute("UPDATE jobs SET status='done',error=NULL")
        db.execute("""UPDATE jobs SET status='pending' WHERE EXISTS(
            SELECT 1 FROM assets a JOIN renditions v ON v.asset_id=a.id
            WHERE a.id=jobs.asset_id AND v.version=jobs.version AND a.deleted_at IS NULL AND v.state='ready'
        )""")
        # Old media tickets are not useful after restoration.
        db.execute("DELETE FROM media_tickets")
    (originals / ".photos-library").write_text("Restored managed photo library\n")
    return {"verified_resources": len(manifest), "unique_files": len(copies), "state": str(state), "originals": str(originals)}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("backup", type=Path)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--originals", type=Path, required=True)
    parser.add_argument("--reserve-bytes", type=int, default=50 * 1024**3)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    if not args.execute:
        parser.error("Stop the server, review empty destination paths, then pass --execute")
    print(json.dumps(restore(args.backup, args.state, args.originals, args.reserve_bytes), indent=2))

if __name__ == "__main__":
    main()
