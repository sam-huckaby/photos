import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("layout_transition", Path(__file__).with_name("migrate-pilot-layout.py"))
migrate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migrate)


class LayoutTransitionTests(unittest.TestCase):
    @contextlib.contextmanager
    def fixture(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            old, new = root / "old", root / "photos"
            old.mkdir(mode=0o700)
            for name in ("state", "cache", "originals", "demo-media"):
                (old / name).mkdir(mode=0o700)
            files = []
            for number in range(37):
                data = f"demo bytes {number}".encode()
                path = old / "demo-media" / f"{number}.jpg"
                path.write_bytes(data)
                files.append({"path": path.name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
            manifest = {"format": "photos-pilot-fixtures-v1", "files": files,
                        "bytes": sum(file["size"] for file in files)}
            manifest_bytes = (json.dumps(manifest, sort_keys=True) + "\n").encode()
            bundle = root / "bundle.tar"
            with tarfile.open(bundle, "w") as archive:
                member = tarfile.TarInfo("manifest.json")
                member.size = len(manifest_bytes)
                archive.addfile(member, io.BytesIO(manifest_bytes))
            setup = {"format": "photos-pilot-setup-v1", "id": "a" * 24, "completed_at": 1,
                     "database_ready": True, "media_complete": True, "reserve_bytes": 100,
                     "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest()}
            (old / "setup-state.json").write_text(json.dumps(setup))
            old_env, new_env = root / "old.env", root / "photos.env"
            old_config, new_config = root / "old-config", root / "photos-config"
            old_config.mkdir()
            (old_config / "photos-pilot-setup-id").write_text(setup["id"] + "\n")
            for name in ("postgresql.conf", "pg_hba.conf", "pg_ident.conf", "start.conf"):
                (old_config / name).write_text("# fixture " + name + "\n")
            values = {"PHOTOS_DATABASE_URL": "postgresql://photos_pilot:preserved-password@127.0.0.1:55432/photos_pilot?sslmode=disable",
                      "PHOTOS_DATABASE_SCHEMA": "photos", "PHOTOS_PG_BIN": str(migrate.PG),
                      "PHOTOS_REQUIRE_MARKER": "true", "PHOTOS_RESERVE_BYTES": "100",
                      "PHOTOS_CACHE_LIMIT_BYTES": "1000"}
            values.update({key: str(old / child) for key, child in (
                ("PHOTOS_DATA", "state"), ("PHOTOS_CACHE", "cache"),
                ("PHOTOS_ORIGINALS", "originals"), ("PHOTOS_INGEST_ROOTS", "demo-media"))})
            old_env.write_text("# photos-pilot-setup:" + setup["id"] + "\n" +
                               "".join(f"{key}={value}\n" for key, value in values.items()))
            user = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid(),
                                   pw_gecos="photos-pilot-setup-" + setup["id"], pw_dir=str(old), pw_shell="/usr/sbin/nologin")
            model = {"renamed": False, "statements": [], "commands": []}
            main = "18 main 5432 online postgres /var/lib/postgresql/18/main"
            old_row = "18 photos_pilot 55432 online postgres /var/lib/postgresql/18/photos_pilot"
            new_row = "18 photos 55432 online postgres /var/lib/postgresql/18/photos"

            def sql(statement, database="postgres"):
                model["statements"].append(statement)
                if statement == "SHOW listen_addresses;":
                    return "127.0.0.1"
                if statement == "SHOW server_encoding;":
                    return "UTF8"
                if statement.startswith("SELECT rolname"):
                    return "photos_pilot|false|false|false|false|false|true|photos-pilot-setup:" + setup["id"] + "|true"
                if statement.startswith("SELECT datname"):
                    return "photos_pilot\npostgres"
                if statement.startswith("SELECT pg_get_userbyid"):
                    return "photos_pilot|UTF8|photos-pilot-setup:" + setup["id"]
                if statement.startswith("SELECT count(*) FROM pg_extension"):
                    return "1"
                return "0"

            def command(argv, **kwargs):
                model["commands"].append(argv)
                if argv[0] == "pg_lsclusters":
                    return main + "\n" + (new_row if model["renamed"] else old_row)
                if argv[0] == "pg_renamecluster":
                    self.assertEqual(argv, ["pg_renamecluster", "18", "photos_pilot", "photos"])
                    old_config.rename(new_config)
                    model["renamed"] = True
                if argv[0] == "usermod":
                    user.pw_gecos = argv[argv.index("--comment") + 1]
                    user.pw_dir = argv[argv.index("--home") + 1]
                return "1"

            def dump(path, argv):
                model["commands"].append(argv)
                migrate.ops.new_private(path, "private fixture safety dump\n")

            def metadata(argv, **kwargs):
                if argv[0] == "pgrep":
                    return subprocess.CompletedProcess(argv, 1, "", "")
                output = "not-found\n"
                if "postgresql@18-photos.service" in argv:
                    output = "/usr/lib/systemd/system/postgresql@.service\n" if "--property=FragmentPath" in argv else ""
                return subprocess.CompletedProcess(argv, 0, output, "")

            real_stat = Path.stat

            def fake_stat(path, *args, **kwargs):
                info = real_stat(path, *args, **kwargs)
                if path in (old, root):
                    fields = list(info)
                    fields[4] = 0
                    return os.stat_result(fields)
                return info

            with patch.multiple(migrate, OLD=old, NEW=new, OLD_ENV=old_env, NEW_ENV=new_env,
                                OLD_CONFIG=old_config, NEW_CONFIG=new_config, JOURNAL=root / "journal.json"), \
                    patch.object(migrate, "target_paths", return_value=[
                        new, new_env, new_config, root / "cluster-data", root / "cluster-log",
                        root / "cluster-pid", root / "application-unit", root / "application-site"]), \
                    patch.object(migrate, "legacy_application_paths", return_value=[root / "legacy-app"]), \
                    patch.object(migrate.sys, "platform", "linux"), \
                    patch.object(migrate.os, "geteuid", return_value=0), \
                    patch.object(Path, "stat", fake_stat), \
                    patch.object(migrate.ops, "private_root_file"), \
                    patch.object(migrate.ops, "checked_ext4"), \
                    patch.object(migrate.pwd, "getpwnam", return_value=user), \
                    patch.object(migrate.subprocess, "run", side_effect=metadata), \
                    patch.object(migrate, "sql", side_effect=sql), \
                    patch.object(migrate.ops, "run", side_effect=command), \
                    patch.object(migrate, "dump", side_effect=dump), \
                    contextlib.redirect_stdout(io.StringIO()):
                yield SimpleNamespace(root=root, old=old, new=new, bundle=bundle, new_env=new_env,
                                      old_env=old_env, files=files, model=model)

    def test_default_is_plan_only(self):
        with patch.object(sys, "argv", ["migrate-pilot-layout.py"]), \
                patch.object(migrate, "preflight") as check, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            migrate.main()
            check.assert_not_called()
            self.assertIn("PLAN ONLY", output.getvalue())

    def test_preflight_authenticates_original_inventory_without_mutation(self):
        with self.fixture() as fixture:
            real_exists = Path.exists
            def isolated_exists(path, *args, **kwargs):
                self.assertTrue(path.is_relative_to(fixture.root), f"Fixture checked live path: {path}")
                return real_exists(path, *args, **kwargs)
            with patch.object(Path, "exists", isolated_exists):
                migrate.preflight(fixture.bundle)
            self.assertTrue(fixture.old.exists())
            self.assertFalse(fixture.new.exists())
            self.assertFalse(migrate.JOURNAL.exists())
            self.assertFalse(any("ALTER " in statement for statement in fixture.model["statements"]))

    def test_transition_fixture_is_private_under_common_operator_umasks(self):
        for mask in (0o022, 0o002):
            with self.subTest(umask=oct(mask)):
                previous = os.umask(mask)
                try:
                    with self.fixture() as fixture:
                        self.assertEqual(fixture.old.stat().st_mode & 0o777, 0o700)
                        migrate.preflight(fixture.bundle)
                        migrate.execute(fixture.bundle)
                        self.assertEqual(fixture.new.stat().st_mode & 0o777, 0o700)
                finally:
                    os.umask(previous)

    def test_refuses_collision_app_data_modified_media_and_prior_journal(self):
        for failure in ("collision", "app-data", "modified-media", "journal", "inventory"):
            with self.subTest(failure=failure), self.fixture() as fixture:
                if failure == "collision":
                    fixture.new.mkdir()
                elif failure == "app-data":
                    (fixture.old / "state/catalog").write_text("preserve user work")
                elif failure == "modified-media":
                    (fixture.old / "demo-media/0.jpg").write_text("external edit")
                elif failure == "journal":
                    migrate.JOURNAL.write_text("{}")
                else:
                    state = fixture.old / "setup-state.json"
                    values = json.loads(state.read_text())
                    values["manifest_sha256"] = "0" * 64
                    state.write_text(json.dumps(values))
                with self.assertRaises(migrate.Refused):
                    migrate.preflight(fixture.bundle)
                self.assertFalse(any("ALTER " in statement for statement in fixture.model["statements"]))
                self.assertTrue(fixture.old.exists())

    def test_transition_preserves_bytes_password_and_only_targets_marked_cluster(self):
        with self.fixture() as fixture:
            identities = {file["path"]: (fixture.old / "demo-media" / file["path"]).stat().st_ino for file in fixture.files}
            migrate.execute(fixture.bundle)
            self.assertFalse(fixture.old.exists())
            self.assertFalse(fixture.old_env.exists())
            for file in fixture.files:
                path = fixture.new / "demo-media" / file["path"]
                self.assertEqual(migrate.ops.sha256(path), file["sha256"])
                self.assertEqual(path.stat().st_ino, identities[file["path"]])
            text = fixture.new_env.read_text()
            self.assertIn("postgresql://photos:preserved-password@127.0.0.1:55432/photos?", text)
            self.assertNotIn(str(fixture.old), text)
            self.assertEqual(fixture.new_env.stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads((fixture.new / "setup-state.json").read_text())["format"], "photos-setup-v1")
            journal = json.loads(migrate.JOURNAL.read_text())
            self.assertTrue(journal["complete"])
            backup = Path(journal["backup"])
            self.assertEqual(backup.stat().st_mode & 0o777, 0o700)
            for name, expected in journal["backup_sha256"].items():
                self.assertEqual(migrate.ops.sha256(backup / name), expected)
            self.assertFalse(any("DROP " in statement for statement in fixture.model["statements"]))
            self.assertFalse(any(cmd[0] in ("nginx", "systemctl", "apt-get") for cmd in fixture.model["commands"]))
            with self.assertRaises(migrate.Refused):
                migrate.preflight(fixture.bundle)

    def test_safety_dump_failure_never_renames_database_or_storage(self):
        with self.fixture() as fixture, patch.object(migrate, "dump", side_effect=migrate.Refused("dump failed")):
            with self.assertRaises(migrate.Refused):
                migrate.execute(fixture.bundle)
            self.assertTrue(fixture.old.exists())
            self.assertFalse(fixture.new.exists())
            self.assertFalse(any("ALTER " in statement for statement in fixture.model["statements"]))
            self.assertTrue(fixture.old_env.exists())


if __name__ == "__main__":
    unittest.main()
