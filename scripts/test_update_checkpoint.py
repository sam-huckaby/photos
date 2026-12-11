"""Catalog-only update safeguards; all files are disposable, PG calls mocked."""
import contextlib
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
import urllib.parse
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("checkpoint_release", Path(__file__).with_name("release.py"))
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)
RELEASE = "photos-" + "a" * 20


class UpdateCheckpointTests(unittest.TestCase):
    @contextlib.contextmanager
    def fixture(self, failure=None):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            state = root / "state"
            state.mkdir()
            (state / "process.lock").touch()
            for name in ("originals", "family", "cache"):
                (root / name).mkdir()
                (root / name / "keep.jpg").write_bytes(b"untouched " + name.encode())
            (root / "family/.photos-trash").mkdir()
            (root / "family/.photos-trash/keep.jpg").write_bytes(b"trashed original")
            destination = root / "checkpoint"
            events = []

            def command(argv, **kwargs):
                events.append((argv, kwargs))
                self.assertNotIn("secret-password", " ".join(str(x) for x in argv))
                self.assertEqual(kwargs["env"]["PGPASSWORD"], "secret-password")
                if argv[0].endswith("psql"):
                    return subprocess.CompletedProcess(argv, 0, "1024\n")
                if argv[0].endswith("pg_dump"):
                    kwargs["stdout"].write(b"PGDMP disposable catalog and recovery journals")
                if failure == Path(argv[0]).name:
                    raise subprocess.CalledProcessError(1, argv, stderr=b"private diagnostics")
                return subprocess.CompletedProcess(argv, 0)

            env = {"PHOTOS_DATABASE_URL": "postgres://photos:secret-password@127.0.0.1:55432/photos",
                   "PHOTOS_DATABASE_SCHEMA": "photos", "PHOTOS_PG_BIN": "/fixture/pg",
                   "PHOTOS_RESERVE_BYTES": "4096"}
            with patch.dict(os.environ, env), \
                    patch.object(release, "current_schema", return_value=("photos", 6)), \
                    patch.object(release.subprocess, "run", side_effect=command), \
                    patch.object(release.shutil, "disk_usage", return_value=SimpleNamespace(free=10**12)):
                yield SimpleNamespace(root=root, state=state, destination=destination, events=events)

    def create(self, fixture):
        return release.catalog_checkpoint(fixture.destination, fixture.state, RELEASE)

    def test_checkpoint_contains_only_catalog_dump_and_receipt_without_reading_media(self):
        with self.fixture() as t:
            before = {p: p.read_bytes() for p in t.root.rglob("*") if p.is_file()}
            # Neither a source walker, application binary nor media hash belongs
            # in this operation; digest is permitted only for the new PG dump.
            digest = release.digest
            def dump_digest(path):
                self.assertEqual(path, t.destination / "photos.dump")
                return digest(path)
            with patch.object(Path, "rglob", side_effect=AssertionError("No tree traversal")), \
                    patch.object(release, "digest", side_effect=dump_digest):
                self.create(t)
                receipt = release.validate_checkpoint(t.destination, "photos", 6)
            self.assertEqual(set(p.name for p in t.destination.iterdir()),
                             {"photos.dump", "manifest.json", "COMPLETE"})
            self.assertFalse(receipt["media_included"])
            self.assertEqual(receipt["release"], RELEASE)
            self.assertEqual((t.destination / "COMPLETE").read_text(), "catalog-only")
            for path, content in before.items():
                self.assertEqual(path.read_bytes(), content)
            self.assertEqual(t.destination.stat().st_mode & 0o777, 0o700)
            self.assertTrue(any(Path(cmd[0]).name == "pg_restore" and "--list" in cmd for cmd, _ in t.events))
            self.assertFalse(any("bin/photos" in str(cmd) for cmd, _ in t.events))

    def test_failed_dump_or_archive_validation_never_marks_complete(self):
        for failure in ("pg_dump", "pg_restore"):
            with self.subTest(failure=failure), self.fixture(failure) as t:
                with self.assertRaises(subprocess.SubprocessError):
                    self.create(t)
                self.assertFalse((t.destination / "COMPLETE").exists())
                self.assertTrue((t.destination / "photos.dump").exists())

    def test_low_space_refuses_before_creating_destination(self):
        with self.fixture() as t, \
                patch.object(release.shutil, "disk_usage", return_value=SimpleNamespace(free=4096)):
            with self.assertRaisesRegex(ValueError, "Insufficient space"):
                self.create(t)
            self.assertFalse(t.destination.exists())

    def test_post_dump_reserve_failure_leaves_incomplete_checkpoint(self):
        with self.fixture() as t, patch.object(release.shutil, "disk_usage",
                side_effect=[SimpleNamespace(free=10**12), SimpleNamespace(free=0)]):
            with self.assertRaisesRegex(ValueError, "reserve"):
                self.create(t)
            self.assertFalse((t.destination / "COMPLETE").exists())

    def test_running_app_lock_prevents_checkpoint(self):
        with self.fixture() as t, (t.state / "process.lock").open("r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                self.create(t)
            self.assertFalse(t.destination.exists())

    def test_existing_destination_and_symlink_are_preserved(self):
        for symlink in (False, True):
            with self.subTest(symlink=symlink), self.fixture() as t:
                if symlink:
                    t.destination.symlink_to(t.root / "absent")
                else:
                    t.destination.mkdir()
                    (t.destination / "unexpected").write_bytes(b"preserve")
                with self.assertRaises(ValueError):
                    self.create(t)
                if symlink:
                    self.assertTrue(t.destination.is_symlink())
                else:
                    self.assertEqual((t.destination / "unexpected").read_bytes(), b"preserve")

    def test_schema_change_during_dump_never_marks_complete(self):
        with self.fixture() as t, patch.object(release, "current_schema",
                side_effect=[("photos", 6), ("photos", 7)]):
            with self.assertRaisesRegex(ValueError, "schema changed"):
                self.create(t)
            self.assertFalse((t.destination / "COMPLETE").exists())

    def test_corrupt_incomplete_stale_and_wrong_schema_checkpoints_are_refused(self):
        cases = ("dump", "marker", "age", "schema", "media", "format")
        for case in cases:
            with self.subTest(case=case), self.fixture() as t:
                self.create(t)
                receipt_path = t.destination / "manifest.json"
                receipt = json.loads(receipt_path.read_text())
                if case == "dump":
                    (t.destination / "photos.dump").write_bytes(b"corrupt")
                elif case == "marker":
                    (t.destination / "COMPLETE").unlink()
                else:
                    key, value = {"age": ("created_at", 1), "schema": ("migration_version", 7),
                                  "media": ("media_included", True), "format": ("format", "unknown")}[case]
                    receipt[key] = value
                    receipt_path.write_text(json.dumps(receipt))
                with self.assertRaises((ValueError, OSError)):
                    release.validate_checkpoint(t.destination, "photos", 6)

    def test_legacy_full_snapshot_still_validates_for_interrupted_recovery(self):
        with self.fixture() as t:
            t.destination.mkdir()
            for name in ("catalog.jsonl", "photos.dump"):
                (t.destination / name).write_bytes(b"legacy")
            receipt = {"format": "photos-postgres-v2", "migration_version": 6,
                       "database_schema": "photos", "created_at": int(release.time.time()),
                       "catalog_sha256": release.digest(t.destination / "catalog.jsonl"),
                       "dump_sha256": release.digest(t.destination / "photos.dump")}
            (t.destination / "manifest.json").write_text(json.dumps(receipt))
            (t.destination / "COMPLETE").write_text("full")
            release.validate_checkpoint(t.destination, "photos", 6)

    def test_activation_accepts_checkpoint_and_refuses_corruption_before_switching(self):
        for corrupt in (False, True):
            with self.subTest(corrupt=corrupt), self.fixture() as t:
                self.create(t)
                if corrupt:
                    (t.destination / "photos.dump").write_bytes(b"corrupt")
                prefix = t.root / "install"
                target = prefix / "releases" / RELEASE
                target.mkdir(parents=True)
                with patch.object(release, "verify", return_value={"target": "x86_64-linux", "schema_version": 7}), \
                        patch.object(release.platform, "system", return_value="Linux"), \
                        patch.object(release.platform, "machine", return_value="x86_64"):
                    if corrupt:
                        with self.assertRaisesRegex(ValueError, "integrity"):
                            release.activate(prefix, RELEASE, t.state, t.destination)
                        self.assertFalse((prefix / "current").exists())
                    else:
                        release.activate(prefix, RELEASE, t.state, t.destination)
                        self.assertEqual((prefix / "current").resolve(), target)


@unittest.skipUnless(os.environ.get("PHOTOS_NATIVE_CHECKPOINT_TEST") == "1",
                     "Opt-in project-local PostgreSQL dump/restore acceptance")
class NativeCheckpointTests(unittest.TestCase):
    def test_real_schema_dump_restores_catalog_and_pending_recovery_journal_without_media(self):
        from postgres import ensure, connection_environment
        base = ensure()
        admin = os.environ | connection_environment(base["PHOTOS_DATABASE_URL"])
        pg = Path(base["PHOTOS_PG_BIN"])
        names = ["photos_checkpoint_" + secrets.token_hex(12) for _ in range(2)]
        created = []

        def sql(database, statement):
            return subprocess.run([str(pg / "psql"), "-XAt", "-v", "ON_ERROR_STOP=1", "-c", statement],
                                  env=admin | {"PGDATABASE": database}, check=True,
                                  capture_output=True, text=True).stdout.strip()

        try:
            for name in names:
                sql("postgres", f'CREATE DATABASE "{name}"')
                created.append(name)
            root = Path(__file__).resolve().parents[1]
            migrations = "\n".join(p.read_text() for p in sorted((root / "server/pg_migrations").glob("*.sql")))
            sql(names[0], "CREATE SCHEMA photos; SET search_path=photos,public;\n" + migrations +
                "\nCREATE TABLE _sqlx_migrations(version bigint PRIMARY KEY);"
                "INSERT INTO _sqlx_migrations VALUES(6);"
                "INSERT INTO users VALUES('owner','owner@example.invalid','not-a-password','Fixture',1);"
                "INSERT INTO libraries(id,name,owner_id) VALUES('library','Fixture','owner');"
                "INSERT INTO library_sources(id,library_id,path,device,inode,created_at) "
                "VALUES('source','library','/fixture/offline-source',1,2,0);"
                "INSERT INTO assets(id,library_id,name,media_type,source_id) "
                "VALUES('asset','library','offline.jpg','photo','source');"
                "INSERT INTO source_operations(id,asset_id,operation,created_at) "
                "VALUES('journal','asset','trash',0);")
            # Media deliberately does not exist: checkpointing must not open it.
            parsed = urllib.parse.urlsplit(base["PHOTOS_DATABASE_URL"])
            environment = base | {"PHOTOS_DATABASE_URL": urllib.parse.urlunsplit(parsed._replace(path="/" + names[0])),
                                  "PHOTOS_DATABASE_SCHEMA": "photos", "PHOTOS_RESERVE_BYTES": "0"}
            with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, environment):
                directory = Path(temporary).resolve()
                state = directory / "state"
                state.mkdir()
                (state / "process.lock").touch()
                destination = directory / "checkpoint"
                release.catalog_checkpoint(destination, state, RELEASE)
                release.validate_checkpoint(destination, "photos", 6)
                self.assertEqual({p.name for p in destination.iterdir()},
                                 {"photos.dump", "manifest.json", "COMPLETE"})
                sql(names[1], "CREATE EXTENSION vector")
                subprocess.run([str(pg / "pg_restore"), "--exit-on-error", "--no-owner",
                                "--dbname", names[1], str(destination / "photos.dump")],
                               env=admin, check=True, capture_output=True)
                for table in ("assets", "library_sources", "source_operations", "_sqlx_migrations"):
                    query = f"SELECT row_to_json(t)::text FROM photos.{table} t"
                    self.assertEqual(sql(names[0], query), sql(names[1], query))
                self.assertEqual(sql(names[1], "SELECT state FROM photos.source_operations WHERE id='journal'"), "pending")
                self.assertEqual(sql(names[0], "SELECT count(*) FROM photos.backup_runs"), "0")
        finally:
            for name in created:
                sql("postgres", f'DROP DATABASE "{name}" WITH (FORCE)')


if __name__ == "__main__":
    unittest.main()
