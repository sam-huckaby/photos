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


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


client = load("setup_client", "setup-server.py")
installer = load("setup_installer", "server-install.py")


class ServerSetupTests(unittest.TestCase):
    def fixture(self, root):
        media = root / "demo-media"
        media.mkdir()
        for number in range(37):
            directory = media / ("nested" if number % 2 else "other")
            directory.mkdir(exist_ok=True)
            (directory / f"{number}.jpg").write_bytes(f"private fixture {number}".encode())
        return media

    def bundle(self, root):
        media = self.fixture(root)
        manifest = client.fixture_manifest(media)
        with patch.object(client, "ROOT", root):
            bundle = client.create_bundle(manifest, directory=media, output=root / "data/private/pilot.tar")
        return media, manifest, bundle

    def test_plan_does_not_connect_or_create_bundle(self):
        with patch.object(sys, "argv", ["setup-server.py", "test-server"]), \
                patch.object(client, "fixture_manifest", return_value={"files": [{}] * 37, "bytes": 123}), \
                patch.object(client, "create_bundle") as bundle, \
                patch.object(client.subprocess, "run") as run, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(client.main(), 0)
            bundle.assert_not_called()
            run.assert_not_called()
            self.assertIn("PLAN ONLY", output.getvalue())

    def test_cancel_before_any_connection(self):
        with patch.object(sys, "argv", ["setup-server.py", "test-server", "--execute"]), \
                patch.object(client, "fixture_manifest", return_value={"files": [{}] * 37, "bytes": 123}), \
                patch.object(sys.stdin, "isatty", return_value=True), \
                patch("builtins.input", return_value="no"), \
                patch.object(client.subprocess, "run") as run, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(client.main(), 0)
            run.assert_not_called()

    def test_private_bundle_round_trip_and_integrity(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            media, manifest, bundle = self.bundle(root)
            self.assertEqual(bundle.stat().st_mode & 0o777, 0o600)
            self.assertEqual(bundle.parent.stat().st_mode & 0o777, 0o700)
            checked, _ = installer.inspect_bundle(bundle, client.digest(bundle))
            self.assertEqual(checked, manifest)
            with self.assertRaises(installer.Refused):
                installer.inspect_bundle(bundle, "0" * 64)
            with tarfile.open(bundle) as archive:
                for file in manifest["files"]:
                    self.assertEqual(archive.extractfile("media/" + file["path"]).read(),
                                     (media / file["path"]).read_bytes())

    def test_fixture_allowlist_and_symlinks(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            media = self.fixture(root)
            (media / "secret.env").write_text("do not upload")
            with self.assertRaises(ValueError):
                client.fixture_manifest(media)
            (media / "secret.env").unlink()
            (media / "link.jpg").symlink_to(media / "other/0.jpg")
            with self.assertRaises(ValueError):
                client.fixture_manifest(media)
            alias = root / "alias"
            alias.symlink_to(media)
            with self.assertRaises(ValueError):
                client.fixture_manifest(alias)

    def test_reject_unsafe_archive_members_and_paths(self):
        for name in ("", ".", "../escape", "/absolute", "x/../y", "a//b", "a/./b"):
            with self.subTest(name=name), self.assertRaises(installer.Refused):
                installer.relative(name)
        installer.relative("nested/safe.jpg")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            _, _, bundle = self.bundle(root)
            with tarfile.open(bundle, "a") as archive:
                member = tarfile.TarInfo("media/link.jpg")
                member.type = tarfile.SYMTYPE
                member.linkname = "/etc/shadow"
                archive.addfile(member)
            with self.assertRaises(installer.Refused):
                installer.inspect_bundle(bundle, client.digest(bundle))

    def test_ext4_requirement_and_symlinked_ancestor(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            with patch.object(installer, "run", return_value="exfat"):
                with self.assertRaises(installer.Refused):
                    installer.checked_ext4(root / "new")
            with patch.object(installer, "run", return_value="ext4"):
                self.assertEqual(installer.checked_ext4(root / "new"), root)
                (root / "alias").symlink_to(root)
                with self.assertRaises(installer.Refused):
                    installer.checked_ext4(root / "alias/new")

    def test_package_plan_disallows_upgrades_and_removals(self):
        self.assertFalse(installer.apt_plan_has_changes("Inst new-package (18.1 Ubuntu:26.04 [amd64])\nConf new-package"))
        for plan in ("Inst existing [18.0] (18.1 Ubuntu [amd64])", "Remv something [1.0]", "Purg something"):
            self.assertTrue(installer.apt_plan_has_changes(plan))

    def test_no_candidate_prevents_package_install(self):
        def command(argv, **kwargs):
            if argv[:2] == ["apt-cache", "policy"]:
                return "Candidate: (none)"
            return ""
        with patch.object(installer, "run", side_effect=command) as run, \
                patch.object(installer.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", "")), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(installer.Refused):
                installer.install_packages()
            self.assertFalse(any("install" in call.args[0] for call in run.call_args_list))

    def test_media_verification_detects_tamper_extra_and_symlink(self):
        with tempfile.TemporaryDirectory() as temporary:
            media = self.fixture(Path(temporary))
            manifest = client.fixture_manifest(media)
            installer.verify_media(media, manifest)
            target = media / manifest["files"][0]["path"]
            original = target.read_bytes()
            target.write_bytes(b"tampered")
            with self.assertRaises(installer.Refused):
                installer.verify_media(media, manifest)
            target.write_bytes(original)
            (media / "extra").write_text("unexpected")
            with self.assertRaises(installer.Refused):
                installer.verify_media(media, manifest)
            (media / "extra").unlink()
            (media / "alias").symlink_to(target)
            with self.assertRaises(installer.Refused):
                installer.verify_media(media, manifest)

    def test_scram_verifier_is_correct_without_plaintext(self):
        import base64
        import hmac
        password = "not-a-real-password"
        verifier = installer.scram_verifier(password)
        self.assertNotIn(password, verifier)
        _, params, keys = verifier.split("$")
        rounds, salt = params.split(":")
        stored, server = [base64.b64decode(value) for value in keys.split(":")]
        salted = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(salt), int(rounds))
        self.assertEqual(stored, hashlib.sha256(hmac.digest(salted, b"Client Key", "sha256")).digest())
        self.assertEqual(server, hmac.digest(salted, b"Server Key", "sha256"))

    def test_copy_checks_space_preserves_bytes_and_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            media, manifest, bundle = self.bundle(root)
            pilot = root / "pilot"
            pilot.mkdir()
            user = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid())
            state = {"id": "a" * 24}
            with patch.object(installer, "STORAGE", pilot), patch.object(installer, "save_state"):
                installer.copy_media(bundle, manifest, state, user, 0)
                installer.copy_media(bundle, manifest, state, user, 0)
                for file in manifest["files"]:
                    self.assertEqual((pilot / "demo-media" / file["path"]).read_bytes(),
                                     (media / file["path"]).read_bytes())
                target = pilot / "demo-media" / manifest["files"][0]["path"]
                target.write_bytes(b"user edits")
                with self.assertRaises(installer.Refused):
                    installer.copy_media(bundle, manifest, state, user, 0)
                self.assertEqual(target.read_bytes(), b"user edits")
            other = root / "no-space"
            other.mkdir()
            with patch.object(installer, "STORAGE", other), \
                    patch.object(installer.shutil, "disk_usage", return_value=SimpleNamespace(free=0)):
                with self.assertRaises(installer.Refused):
                    installer.copy_media(bundle, manifest, {"id": "b" * 24}, user, 1)
                self.assertFalse((other / "demo-media").exists())

    def test_account_creation_uses_valid_gecos_and_preserves_setup_id(self):
        state = {"id": "d3081e4bd371d5a6f44d60cb"}
        user = SimpleNamespace(pw_uid=999, pw_gid=999,
                               pw_gecos="photos-setup-" + state["id"],
                               pw_shell="/usr/sbin/nologin")
        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(installer, "STORAGE", Path(temporary)), \
                patch.object(installer.pwd, "getpwnam", side_effect=[KeyError("photos"), user]), \
                patch.object(installer, "run") as run, \
                patch.object(installer.os, "chown"):
            self.assertIs(installer.account(state), user)
            argv = run.call_args.args[0]
            comment = argv[argv.index("--comment") + 1]
            self.assertEqual(comment, user.pw_gecos)
            for forbidden in (":", "\n", "\r"):
                self.assertNotIn(forbidden, comment)
            self.assertEqual(installer.MARKER + state["id"],
                             "photos-setup:" + state["id"])

    def test_account_resume_accepts_only_matching_nonroot_nologin_account(self):
        state = {"id": "a" * 24}
        expected = dict(pw_uid=999, pw_gid=999,
                        pw_gecos="photos-setup-" + state["id"],
                        pw_shell="/usr/sbin/nologin")
        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(installer, "STORAGE", Path(temporary)), \
                patch.object(installer, "run") as run, \
                patch.object(installer.os, "chown"):
            user = SimpleNamespace(**expected)
            with patch.object(installer.pwd, "getpwnam", return_value=user):
                self.assertIs(installer.account(state), user)
            for change in ({"pw_uid": 0}, {"pw_gecos": "foreign account"},
                           {"pw_shell": "/bin/bash"}):
                with self.subTest(change=change), \
                        patch.object(installer.pwd, "getpwnam",
                                     return_value=SimpleNamespace(**(expected | change))):
                    with self.assertRaises(installer.Refused):
                        installer.account(state)
            run.assert_not_called()

    def test_existing_foreign_database_role_never_gets_reset(self):
        with tempfile.TemporaryDirectory() as temporary:
            env = Path(temporary) / "pilot.env"
            with patch.object(installer, "ENV_FILE", env), \
                    patch.object(installer, "psql", return_value="foreign role") as psql:
                with self.assertRaises(installer.Refused):
                    installer.configure_database({"id": "a" * 24, "reserve_bytes": 1024})
                self.assertEqual(len(psql.call_args_list), 1)
                self.assertNotIn("ALTER", psql.call_args.args[0])
                self.assertEqual(env.stat().st_mode & 0o777, 0o600)

    def check_cluster_configuration(self, existing):
        state = {"id": "a" * 24}
        main_row = "18 main 5432 online postgres /var/lib/postgresql/18/main\n"
        with tempfile.TemporaryDirectory() as temporary:
            config = Path(temporary).resolve() / "photos"
            data = config.parent / "cluster-data"
            pilot_row = f"18 photos 55432 down postgres {data}\n"
            if existing:
                config.mkdir()
                (config / "photos-setup-id").write_text(state["id"] + "\n")
                (config / "postgresql.conf").write_text("listen_addresses = 127.0.0.1\n")
            queries = 0

            def command(argv, **kwargs):
                nonlocal queries
                if argv[0] == "pg_lsclusters":
                    queries += 1
                    return main_row + (pilot_row if existing or queries > 1 else "")
                if "-C" in argv:
                    return "127.0.0.1"
                if argv[0] == "pg_createcluster":
                    config.mkdir()
                    (config / "postgresql.conf").write_text("#listen_addresses = 'localhost'\n")
                return ""

            # Only simulate package-tool calls; never create/start a real DB.
            real_exists = Path.exists
            def isolated_exists(path, *args, **kwargs):
                self.assertTrue(path.is_relative_to(config.parent), f"Fixture checked live path: {path}")
                return real_exists(path, *args, **kwargs)
            with patch.object(installer, "CLUSTER_CONFIG", config), \
                    patch.object(installer, "CLUSTER_DATA", data), \
                    patch.object(Path, "exists", isolated_exists), \
                    patch.object(installer, "checked_ext4"), \
                    patch.object(installer, "private_root_file"), \
                    patch.object(installer, "save_state"), \
                    patch.object(installer, "run", side_effect=command) as run:
                installer.create_cluster(state)
            commands = [call.args[0] for call in run.call_args_list]
            text = (config / "postgresql.conf").read_text()
            for key, value in installer.CLUSTER_SETTINGS.items():
                self.assertIn(f"{key} = {value}\n", text)
            self.assertNotIn("listen_addresses = 127.0.0.1", text)
            self.assertFalse(any(cmd[0] == "pg_conftool" for cmd in commands))
            parse_index = next(i for i, cmd in enumerate(commands) if "-C" in cmd)
            start_index = next(i for i, cmd in enumerate(commands) if cmd[0] == "pg_ctlcluster")
            self.assertLess(parse_index, start_index)
            self.assertTrue(state["cluster_ready"])
            create = [cmd for cmd in commands if cmd[0] == "pg_createcluster"]
            if existing:
                self.assertEqual(create, [])
            else:
                self.assertIn("--encoding=UTF8", create[0])
                self.assertIn("--locale=C", create[0])
            for cmd in commands:
                self.assertNotIn("pg_dropcluster", cmd)
                if cmd[0] in ("pg_conftool", "pg_ctlcluster", "pg_createcluster"):
                    self.assertEqual(cmd[1:3], ["18", "photos"])

    def test_fresh_cluster_quotes_config_and_initializes_utf8(self):
        self.check_cluster_configuration(existing=False)

    def test_config_repair_preserves_other_settings_permissions_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as temporary:
            config = Path(temporary).resolve() / "postgresql.conf"
            config.write_text("port = 55432\nlisten_addresses = 127.0.0.1\n"
                              "shared_buffers = 128MB\n# operator comment\n"
                              "listen_addresses = 'localhost'\n")
            config.chmod(0o640)
            installer.write_cluster_config(config)
            repaired = config.read_text()
            self.assertIn("port = 55432\n", repaired)
            self.assertIn("# operator comment\n", repaired)
            self.assertEqual(repaired.count("\nlisten_addresses = "), 1)
            self.assertEqual(config.stat().st_mode & 0o777, 0o640)
            installer.write_cluster_config(config)
            self.assertEqual(config.read_text(), repaired)
            alias = config.with_name("alias.conf")
            alias.symlink_to(config)
            with self.assertRaises(installer.Refused):
                installer.write_cluster_config(alias)

    def test_repaired_config_with_actual_postgresql_parser_when_available(self):
        candidates = [Path("/opt/homebrew/opt/postgresql@18/bin/postgres"),
                      Path("/usr/lib/postgresql/18/bin/postgres")]
        binary = next((path for path in candidates if path.is_file()), None)
        if binary is None or os.geteuid() == 0:
            self.skipTest("Requires local PostgreSQL 18 parser under a nonroot user")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            config = root / "postgresql.conf"
            config.write_text("listen_addresses = 127.0.0.1\n")
            argv = [str(binary), "-D", str(root), "-c", "config_file=" + str(config),
                    "-C", "listen_addresses"]
            broken = subprocess.run(argv, text=True, capture_output=True)
            self.assertNotEqual(broken.returncode, 0)
            installer.write_cluster_config(config)
            repaired = subprocess.run(argv, text=True, capture_output=True)
            self.assertEqual(repaired.returncode, 0, repaired.stderr)
            self.assertEqual(repaired.stdout.strip(), "127.0.0.1")

    def test_resume_repairs_only_marked_cluster_without_recreating_it(self):
        self.check_cluster_configuration(existing=True)

    def test_database_explicit_utf8_from_template0_and_existing_encoding_guard(self):
        for existing in ("", "photos|SQL_ASCII|photos-setup:" + "a" * 24):
            with self.subTest(existing=bool(existing)), tempfile.TemporaryDirectory() as temporary:
                state = {"id": "a" * 24, "reserve_bytes": 1024}

                def sql(statement, database="postgres"):
                    if statement.startswith("SELECT pg_get_userbyid"):
                        return existing
                    if statement == "SHOW server_encoding;":
                        return "UTF8"
                    if statement.startswith("SELECT count(*) FROM pg_extension"):
                        return "1"
                    if statement.startswith("SELECT '[1,0]'"):
                        return "0"
                    if statement == "SHOW listen_addresses;":
                        return "127.0.0.1"
                    return ""

                with patch.object(installer, "ENV_FILE", Path(temporary) / "pilot.env"), \
                        patch.object(installer, "psql", side_effect=sql) as psql, \
                        patch.object(installer, "run", return_value="1"), \
                        patch.object(installer, "save_state"):
                    if existing:
                        with self.assertRaises(installer.Refused):
                            installer.configure_database(state)
                    else:
                        installer.configure_database(state)
                statements = [call.args[0] for call in psql.call_args_list]
                creates = [s for s in statements if s.startswith("CREATE DATABASE")]
                if existing:
                    self.assertEqual(creates, [])
                else:
                    self.assertIn("TEMPLATE template0 ENCODING 'UTF8'", creates[0])
                    self.assertIn("SHOW server_encoding;", statements)
                self.assertFalse(any("DROP DATABASE" in s or "ALTER DATABASE" in s for s in statements))

    def test_upload_bootstrap_only_in_disposable_local_home(self):
        # Invoke the upload receiver locally with a fake home, never SSH/sudo.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            _, _, bundle = self.bundle(root)
            home = root / "home"
            home.mkdir()
            env = dict(os.environ, HOME=str(home))
            args = [sys.executable, "-c", client.BOOTSTRAP, str(bundle.stat().st_size),
                    client.digest(bundle), client.digest(client.INSTALLER)]
            result = subprocess.run(args, input=bundle.read_bytes(), capture_output=True, env=env)
            self.assertEqual(result.returncode, 0, result.stderr.decode())
            stage = Path(json.loads(result.stdout.decode().removeprefix("PHOTOS_SETUP_STAGE "))["path"])
            self.assertTrue(stage.is_relative_to(home))
            self.assertEqual(client.digest(stage / "bundle.tar"), client.digest(bundle))
            self.assertEqual((stage / "install-server.py").stat().st_mode & 0o777, 0o600)
            args[-2] = "0" * 64
            failed = subprocess.run(args, input=bundle.read_bytes(), capture_output=True, env=env)
            self.assertNotEqual(failed.returncode, 0)
            self.assertNotIn(b"PHOTOS_SETUP_STAGE", failed.stdout)


if __name__ == "__main__":
    unittest.main()
