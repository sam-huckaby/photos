import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


manager = load("photos_manager_tests", "manage-server.py")
publisher = load("photos_publish_tests", "publish.py")
builder = load("photos_builder_tests", "checkout-update.py")
cleaner = load("photos_old_build_cleanup_tests", "clean-build-worktrees.py")


class MakeWorkflowTests(unittest.TestCase):
    def test_management_execution_needs_no_terminal_or_typed_confirmation(self):
        for action in ("update", "rollback", "recover"):
            with self.subTest(action=action), tempfile.TemporaryDirectory() as temporary:
                with patch.object(manager.sys, "argv", ["manage-server.py", action, "--execute"]), \
                        patch.object(manager.sys.stdin, "isatty", return_value=False), \
                        patch("builtins.input", side_effect=AssertionError("Unexpected confirmation prompt")), \
                        patch.object(manager.deploy, "prerequisites", return_value=({}, None)), \
                        patch.object(manager.deploy, "STORAGE", Path(temporary)), \
                        patch.object(manager.deploy, "DIAGNOSTICS", False), \
                        patch.object(manager.os, "umask"), \
                        patch.object(manager, "lifecycle", return_value={}), \
                        patch.object(manager, "preflight"), \
                        patch.object(manager, "transition") as transition, \
                        patch.object(manager, "recover") as recover, \
                        contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(manager.main(), 0)
                    if action == "recover":
                        recover.assert_called_once()
                        transition.assert_not_called()
                    else:
                        transition.assert_called_once()
                        recover.assert_not_called()

    def test_shell_syntax_and_make_targets_do_not_deploy_by_default(self):
        root = Path(__file__).resolve().parents[1]
        for script in ("manage.sh", "build.sh", "build-linux.sh"):
            result = subprocess.run(["bash", "-n", str(root / "scripts" / script)], capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
        help_result = subprocess.run(["make"], cwd=root, text=True, capture_output=True)
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        for target in ("build", "test-tools", "publish", "deploy-preview", "update", "status", "logs", "rollback", "recover"):
            self.assertIn("make " + target, help_result.stdout)
        for target in ("update", "rollback", "recover", "publish"):
            result = subprocess.run(["make", "-n", target], cwd=root, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("git push", result.stdout)  # Targets delegate; no implicit recipe interpolation.

    def test_publish_allowlist_excludes_personal_media_credentials_and_unknown_files(self):
        for path in ("Makefile", "scripts/manage-server.py", "server/src/api.rs", "web/src/main.tsx",
                     "docs/make-workflow.md", "deploy/server-config.example.json", "ios/Photos/PhotoAPI.swift"):
            self.assertTrue(publisher.allowed(path), path)
        for path in ("data/private.json", "demo-media/photo.jpg", ".env", "deploy/server-config.local.json",
                     "deploy/private-key.pem", "docs/credentials.json", "web/dist/index.html", "bin/photos",
                     "backup/photos.dump", "../secrets.py", "/absolute/path", "web/src/config.local.ts"):
            self.assertFalse(publisher.allowed(path), path)

    def test_publish_refuses_source_changes_from_build_without_committing(self):
        first = (["README.md"], {"README.md": ("before", 0)})
        after = (["README.md"], {"README.md": ("after", 0)})
        commands = []
        def git(*args, **kwargs):
            commands.append(args)
            if args[:2] == ("symbolic-ref", "--quiet"):
                return b"main\n"
            if args[:2] == ("config", "--get"):
                return b"origin\n" if args[-1].endswith(".remote") else b"refs/heads/main\n"
            if args[:2] == ("rev-parse", "--git-common-dir"):
                return b".git\n"
            return b"a" * 40
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / ".git").mkdir()
            with patch.object(publisher, "ROOT", root), patch.dict(os.environ, {"MESSAGE": "reviewed change"}), \
                    patch.object(publisher.os, "geteuid", return_value=1000), \
                    patch.object(publisher, "git", side_effect=git), \
                    patch.object(publisher, "changes", side_effect=[first, after]), \
                    patch.object(publisher.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)):
                with self.assertRaises(RuntimeError):
                    publisher.main()
        self.assertFalse(any(args[0] in ("add", "commit", "push") for args in commands))

    def test_publish_commits_only_reviewed_sources_to_disposable_local_remote(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            repo, remote = root / "photos", root / "fixture-remote.git"
            repo.mkdir()
            real_run = subprocess.run
            def git(*args):
                return real_run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)
            git("init", "-q")
            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@example.com")
            git("config", "commit.gpgsign", "false")
            git("config", "core.hooksPath", str(root / "no-hooks"))
            (repo / "README.md").write_text("initial")
            (repo / ".gitignore").write_text("/data/\n")
            git("add", "--", "README.md", ".gitignore")
            git("commit", "-q", "-m", "fixture")
            git("branch", "-M", "main")
            real_run(["git", "init", "--bare", "-q", str(remote)], check=True, capture_output=True)
            git("remote", "add", "origin", str(remote))
            git("push", "-q", "-u", "origin", "main")
            (repo / "README.md").write_text("reviewed source")
            (repo / "docs").mkdir()
            (repo / "docs/new.md").write_text("new reviewed source")
            (repo / "data").mkdir()
            (repo / "data/private.env").write_text("not redistributable")
            def commands(argv, **kwargs):
                if argv == ["bash", "scripts/build.sh"]:
                    return subprocess.CompletedProcess(argv, 0)
                if argv[0] == "git":
                    if kwargs.get("stdout") is None:
                        kwargs["stdout"] = subprocess.PIPE
                    if kwargs.get("stderr") is None:
                        kwargs["stderr"] = subprocess.PIPE
                return real_run(argv, **kwargs)
            with patch.object(publisher, "ROOT", repo), patch.dict(os.environ, {"MESSAGE": "reviewed"}), \
                    patch.object(publisher.os, "geteuid", return_value=1000), \
                    patch.object(publisher.subprocess, "run", side_effect=commands):
                publisher.main()
            self.assertEqual(git("status", "--porcelain").stdout, "")
            paths = git("ls-tree", "-r", "--name-only", "HEAD").stdout
            self.assertIn("docs/new.md", paths)
            self.assertNotIn("private.env", paths)
            self.assertEqual(git("rev-parse", "HEAD").stdout, git("rev-parse", "origin/main").stdout)

    def test_staging_cleanup_preserves_unexpected_or_foreign_owned_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            repo = root / "photos"
            repo.mkdir()
            build = root / "stage"
            build.mkdir()
            (build / builder.MARKER).write_text(json.dumps({"format": "photos-build-staging-v1", "files": {}}))
            (build / "personal-photo.jpg").write_text("preserve")
            with patch.object(builder, "ROOT", repo), patch.object(builder, "git") as git:
                with self.assertRaises(RuntimeError):
                    builder.clear_staging(build)
                git.assert_not_called()
            self.assertTrue((build / "personal-photo.jpg").exists())
            real = Path.lstat
            def foreign(path, *args, **kwargs):
                info = real(path, *args, **kwargs)
                fields = list(info)
                fields[4] = os.getuid() + 1
                return os.stat_result(fields)
            with patch.object(Path, "lstat", foreign):
                with self.assertRaises(RuntimeError):
                    builder.clear_staging(build)

    def test_old_worktree_cleanup_is_explicit_scoped_and_preserves_unexpected_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            repo = root / "photos"
            repo.mkdir()
            def git(*args):
                return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)
            git("init", "-q")
            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@example.com")
            git("config", "commit.gpgsign", "false")
            git("config", "core.hooksPath", str(root / "no-hooks"))
            (repo / "README.md").write_text("preserve")
            (repo / ".gitignore").write_text("/target/\n")
            git("add", ".")
            git("commit", "-q", "-m", "fixture")
            build = root / ".photos-build-fixture"
            unrelated = root / "personal-worktree"
            for path in (build, unrelated):
                git("worktree", "add", "--quiet", "--detach", str(path), "HEAD")
            (build / "target").mkdir()
            (build / "target/generated").write_text("generated")
            (build / "private.jpg").write_text("preserve")
            with patch.object(cleaner, "ROOT", repo):
                with self.assertRaises(RuntimeError):
                    cleaner.cleanup(build)
                self.assertTrue((build / "target/generated").exists())
                (build / "private.jpg").unlink()  # Remove only this test's disposable sentinel.
                real_lstat = Path.lstat
                def foreign(path, *args, **kwargs):
                    info = real_lstat(path, *args, **kwargs)
                    fields = list(info)
                    fields[4] = os.getuid() + 1
                    return os.stat_result(fields)
                with patch.object(Path, "lstat", foreign):
                    with self.assertRaises(RuntimeError):
                        cleaner.cleanup(build)
                (build / "README.md").write_text("source edit")
                with self.assertRaises(subprocess.CalledProcessError):
                    cleaner.cleanup(build)
                (build / "README.md").write_text("preserve")
                with self.assertRaises(RuntimeError):
                    cleaner.cleanup(unrelated)
                cleaner.cleanup(build)
            self.assertFalse(build.exists())
            self.assertTrue(unrelated.exists())
            self.assertEqual((repo / "README.md").read_text(), "preserve")

    def test_repeated_packaging_reuses_one_directory_without_dirtying_checkout(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            repo = root / "photos"
            build = repo / "build/photos-release"
            repo.mkdir()
            def git(*args):
                return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)
            git("init", "-q")
            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@example.com")
            git("config", "commit.gpgsign", "false")
            git("config", "core.hooksPath", str(root / "no-hooks"))
            (repo / "README.md").write_text("preserve main checkout")
            (repo / ".gitignore").write_text("/target/\n/build/photos-release/\n/web/dist/\n")
            wrapper = repo / "deploy/media-sandbox/ffmpeg"
            wrapper.parent.mkdir(parents=True)
            wrapper.write_text("# fixture\n")
            wrapper.chmod(0o644)
            (repo / "server/src").mkdir(parents=True)
            (repo / "server/pg_migrations").mkdir()
            (repo / "scripts").mkdir()
            for name in ("Cargo.lock", "server/src/main.rs", "scripts/build-linux.sh",
                         "server/pg_migrations/0001_fixture.sql"):
                (repo / name).write_text("# fixture\n")
            git("add", ".")
            git("commit", "-q", "-m", "fixture")
            (repo / "web/dist").mkdir(parents=True)
            (repo / "web/dist/index.html").write_text("web")
            (repo / "target/release").mkdir(parents=True)
            binary = repo / "target/release/photos"
            header = bytearray(64)
            header[:6] = b"\x7fELF\x02\x01"
            header[18:20] = (62).to_bytes(2, "little")
            binary.write_bytes(header)
            with patch.object(builder, "ROOT", repo):
                for _ in range(3):
                    builder.stage_checkout(build, binary)
                    builder.release.verify(build, linux=True)
                    builder.clean()
                self.assertEqual(len(list((repo / "build").iterdir())), 1)
                (build / "README.md").write_text("unexpected edit")
                with self.assertRaises(RuntimeError):
                    builder.stage_checkout(build, binary)
            self.assertEqual((build / "README.md").read_text(), "unexpected edit")
            self.assertEqual((repo / "README.md").read_text(), "preserve main checkout")
            self.assertEqual((repo / "deploy/media-sandbox/ffmpeg").stat().st_mode & 0o777, 0o644)
            self.assertEqual(git("status", "--porcelain").stdout, "")
            self.assertEqual(git("worktree", "list").stdout.count("\n"), 1)

    def test_checkout_update_reuses_target_dir_and_privileged_python_disables_cache(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary).resolve() / "photos"
            repo.mkdir()
            def git(*args, **kwargs):
                return "a" * 40 if args == ("rev-parse", "HEAD") else ""
            with patch.object(builder, "ROOT", repo), patch.object(builder.sys, "platform", "linux"), \
                    patch.object(builder.os, "geteuid", return_value=1000), \
                    patch.object(builder, "git", side_effect=git), \
                    patch.object(builder, "stage_checkout") as stage, \
                    patch.object(builder.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "rustc 1.100.1 fixture")) as commands, \
                    patch.dict(os.environ, {"CARGO_TARGET_DIR": "/outside/unused"}), \
                    contextlib.redirect_stdout(io.StringIO()):
                builder.main()
            build_calls = [call for call in commands.call_args_list if call.args[0][0] == "nice"]
            directory = build_calls[0].kwargs["cwd"]
            self.assertEqual(directory, repo)
            self.assertEqual(build_calls[0].kwargs["env"]["CARGO_TARGET_DIR"], str(repo / "target"))
            sudo = next(call.args[0] for call in commands.call_args_list if call.args[0][0] == "sudo")
            self.assertEqual(sudo[:4], ["sudo", "/usr/bin/python3", "-B", "-I"])
            stage.assert_called_once_with(repo / "build/photos-release", repo / "target/release/photos")
            self.assertEqual(list(repo.parent.glob(".photos-build-*")), [])

    def test_unexpected_build_changes_block_privileged_deployment(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary).resolve() / "photos"
            repo.mkdir()
            with patch.object(builder, "ROOT", repo), patch.object(builder.sys, "platform", "linux"), \
                    patch.object(builder.os, "geteuid", return_value=1000), \
                    patch.object(builder, "git", side_effect=lambda *args, **kw: "a" * 40 if args == ("rev-parse", "HEAD") else ""), \
                    patch.object(builder, "clean", side_effect=[None, RuntimeError("source changed")]), \
                    patch.object(builder, "stage_checkout") as stage, \
                    patch.object(builder.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "rustc 1.100.1 fixture")) as commands, \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(RuntimeError):
                    builder.main()
            self.assertFalse(any(call.args[0][0] == "sudo" for call in commands.call_args_list))
            stage.assert_not_called()
            self.assertEqual(list(repo.parent.glob(".photos-build-*")), [])

    def test_wrong_linux_toolchain_refuses_before_build_or_sudo(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary).resolve() / "photos"
            repo.mkdir()
            with patch.object(builder, "ROOT", repo), patch.object(builder.sys, "platform", "linux"), \
                    patch.object(builder.os, "geteuid", return_value=1000), \
                    patch.object(builder, "git", return_value=""), \
                    patch.object(builder.subprocess, "run", return_value=subprocess.CompletedProcess(
                        [], 0, "rustc 1.99.0 fixture")) as commands:
                with self.assertRaisesRegex(RuntimeError, "1.100.1"):
                    builder.main()
            self.assertEqual(commands.call_count, 1)
            self.assertEqual(list(repo.parent.glob(".photos-build-*")), [])


class ServerLifecycleTests(unittest.TestCase):
    def test_retention_preview_reads_only_old_schema_columns_and_never_mutates(self):
        with patch.object(manager.deploy, "database_query", return_value="7") as query:
            self.assertEqual(manager.eligible_managed_trash(), 7)
        sql = query.call_args.args[0]
        self.assertIn("a.source_id IS NULL", sql)
        self.assertIn("r.status='verified'", sql)
        self.assertNotIn("purged_at", sql)  # Works before migration 6.
        self.assertNotIn("DELETE", sql)
        self.assertNotIn("UPDATE", sql)

    def test_post_start_https_retries_are_bounded_and_keep_normal_validation(self):
        receipt = {"proxy_enabled": True, "nginx_listeners": ["80", "443"]}
        with patch.object(manager.deploy, "wait_ready") as ready, \
                patch.object(manager.deploy, "https_ready", side_effect=[manager.Refused("not yet"), None]) as https, \
                patch.object(manager.time, "sleep"):
            manager.wait_healthy(receipt)
            ready.assert_called_once()
            self.assertEqual(https.call_count, 2)
            https.assert_called_with(["80", "443"])
        with patch.object(manager.deploy, "wait_ready"), \
                patch.object(manager.deploy, "https_ready", side_effect=manager.Refused("still failing")) as https, \
                patch.object(manager.time, "sleep"):
            with self.assertRaises(manager.Refused):
                manager.wait_healthy(receipt)
            self.assertEqual(https.call_count, 3)

    @contextlib.contextmanager
    def fixture(self, *, new_schema=5, failure=None):
        deploy = manager.deploy
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            prefix, storage = root / "app", root / "data"
            (prefix / "releases").mkdir(parents=True)
            storage.mkdir()
            for name in ("state", "originals", "cache", "deploy-snapshots"):
                (storage / name).mkdir(mode=0o700)
            (storage / "state/process.lock").touch()
            (storage / "originals/preserve.jpg").write_bytes(b"original bytes")
            old, new = "photos-" + "a" * 20, "photos-" + "b" * 20
            old_dir = prefix / "releases" / old
            old_dir.mkdir()
            (old_dir / "scripts").mkdir()
            (old_dir / "scripts/release.py").write_text("# legacy release helper\n")
            (prefix / "current").symlink_to(old_dir)
            source = root / "build"
            (source / "scripts").mkdir(parents=True)
            shutil.copyfile(Path(__file__).with_name("manage-server.py"), source / "scripts/manage-server.py")
            infos = {old: {"id": old, "schema_version": 5}, new: {"id": new, "schema_version": new_schema}}
            receipt = {"installed": True, "bootstrap_disabled": True, "release": old,
                       "access_sha256": "c" * 64, "nginx_listeners": ["80", "443"],
                       "proxy_enabled": False}
            receipt_path = storage / "deployment.json"
            receipt_path.write_text(json.dumps(receipt))
            model = {"schema": 5, "active": True, "events": [], "failure": failure}
            setup = {"id": "d" * 24}
            user = SimpleNamespace(pw_uid=os.getuid())

            def current():
                return (prefix / "current").resolve().name

            def checked(directory):
                return infos[old] if directory == old_dir else infos[new]

            def stage(directory, target):
                destination = prefix / "releases" / new
                destination.mkdir()
                (destination / "scripts").mkdir()
                shutil.copyfile(Path(__file__).with_name("release.py"), destination / "scripts/release.py")
                return destination

            def command(argv, **kwargs):
                model["events"].append(list(argv))
                if argv[:2] == ["systemctl", "show"]:
                    if "--property=FragmentPath" in argv:
                        return str(root / "photos.service")
                    if "--property=DropInPaths" in argv:
                        return ""
                    if "--property=LoadState" in argv:
                        return "loaded"
                    return "inactive"
                if argv[:2] == ["systemctl", "is-active"]:
                    return "active" if model["active"] else "inactive"
                if argv[:2] == ["systemctl", "stop"]:
                    if argv[-1] == deploy.SERVICE:
                        model["active"] = False
                    return ""
                if argv[:2] == ["systemctl", "start"]:
                    model["active"] = True
                    return ""
                if argv[0] == "systemd-run":
                    if "catalog-checkpoint" in argv:
                        self.assertNotIn("--include-originals", argv)
                        self.assertFalse(any(str(x).endswith("/bin/photos") for x in argv))
                        snapshot = Path(argv[argv.index("catalog-checkpoint") + 1])
                        snapshot.mkdir()
                        (snapshot / "schema").write_text(str(model["schema"]))
                        if model["failure"] == "backup":
                            raise manager.Refused("backup failed")
                        if model["failure"] == "outside-change":
                            changed = json.loads(receipt_path.read_text())
                            changed["operator_note"] = "preserve outside change"
                            receipt_path.write_text(json.dumps(changed))
                    else:
                        self.assertIn("doctor", argv)
                        model["schema"] = infos[current()]["schema_version"]
                        if model["failure"] == "doctor":
                            raise manager.Refused("migration failed")
                    return ""
                if "activate" in argv:
                    target = argv[argv.index("activate") + 1]
                    snapshot = Path(argv[argv.index("--backup") + 1])
                    self.assertEqual(int((snapshot / "schema").read_text()), model["schema"])
                    (prefix / "current").unlink()
                    (prefix / "current").symlink_to(prefix / "releases" / target)
                    self.assertNotIn("fixture-password", " ".join(str(x) for x in argv))
                return ""

            def healthy():
                if model["failure"] == "health" and current() == new:
                    raise manager.Refused("new code unhealthy")

            args = SimpleNamespace(action="update", release=source, revision="e" * 40, backup_timeout=3600)
            with patch.multiple(deploy, PREFIX=prefix, STORAGE=storage, STATE=receipt_path,
                                UNIT=root / "photos.service"), \
                    patch.object(manager, "LIFECYCLE", storage / "update-state.json"), \
                    patch.object(deploy, "load_state", side_effect=lambda ignored: json.loads(receipt_path.read_text())), \
                    patch.object(deploy, "verify_owned"), patch.object(deploy, "private_file"), \
                    patch.object(deploy, "immutable_release"), patch.object(deploy, "require_matching_coordinator"), \
                    patch.object(deploy, "checked_release", side_effect=checked), \
                    patch.object(deploy, "release_tool", return_value=SimpleNamespace(stage=stage)), \
                    patch.object(deploy, "database_query", side_effect=lambda ignored: str(model["schema"])), \
                    patch.object(deploy, "environment", return_value={"PHOTOS_DATABASE_URL": "fixture-password"}), \
                    patch.object(deploy, "ready"), patch.object(deploy, "tls_prerequisites"), \
                    patch.object(deploy, "https_ready"), patch.object(deploy, "wait_ready", side_effect=healthy), \
                    patch.object(deploy, "run", side_effect=command), contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                yield SimpleNamespace(root=root, prefix=prefix, storage=storage, old=old, new=new,
                                      setup=setup, user=user, args=args, model=model, receipt=receipt_path,
                                      current=current)

    def test_update_snapshot_precedes_new_migrations_and_only_photos_is_stopped(self):
        with self.fixture(new_schema=6) as fixture:
            state = manager.lifecycle()
            manager.transition(fixture.args, fixture.setup, fixture.user, state)
            events = fixture.model["events"]
            backup = next(i for i, cmd in enumerate(events) if cmd[0] == "systemd-run" and "catalog-checkpoint" in cmd)
            activate = next(i for i, cmd in enumerate(events) if "activate" in cmd)
            doctor = next(i for i, cmd in enumerate(events) if cmd[0] == "systemd-run" and "doctor" in cmd)
            self.assertLess(backup, activate)
            self.assertLess(activate, doctor)
            self.assertIn(str(fixture.prefix / "releases" / fixture.new / "scripts/release.py"), [str(x) for x in events[backup]])
            self.assertIn(fixture.old, events[backup])
            self.assertFalse(any("--include-originals" in cmd or "backup" in cmd for cmd in events))
            self.assertEqual(fixture.current(), fixture.new)
            self.assertEqual(state["operation"]["phase"], "complete")
            self.assertEqual((fixture.prefix / "previous").resolve().name, fixture.old)
            self.assertEqual((fixture.storage / "originals/preserve.jpg").read_bytes(), b"original bytes")
            for cmd in events:
                if cmd[:2] in (["systemctl", "stop"], ["systemctl", "start"]):
                    self.assertEqual(cmd[-1], "photos.service")
                self.assertNotIn("nginx", cmd)
                self.assertNotIn("apt-get", cmd)

    def test_schema_advanced_failure_never_restarts_old_binary(self):
        with self.fixture(new_schema=6, failure="doctor") as fixture:
            state = manager.lifecycle()
            with self.assertRaises(manager.Refused):
                manager.transition(fixture.args, fixture.setup, fixture.user, state)
            self.assertEqual(fixture.model["schema"], 6)
            self.assertEqual(fixture.current(), fixture.new)
            self.assertFalse(fixture.model["active"])
            self.assertTrue(state["operation"]["recovery_blocked"])
            self.assertNotEqual(state["operation"]["phase"], "recovered")
            self.assertFalse(any("activate" in cmd and cmd[cmd.index("activate") + 1] == fixture.old
                                 for cmd in fixture.model["events"]))
            self.assertTrue(any(cmd[:2] == ["systemctl", "stop"] and cmd[-1].startswith("photos-maint-")
                                for cmd in fixture.model["events"]))

    def test_same_schema_failed_start_restores_code_without_restoring_data(self):
        with self.fixture(failure="health") as fixture:
            state = manager.lifecycle()
            with self.assertRaises(manager.Refused):
                manager.transition(fixture.args, fixture.setup, fixture.user, state)
            self.assertEqual(fixture.current(), fixture.old)
            self.assertTrue(fixture.model["active"])
            self.assertEqual(state["operation"]["phase"], "recovered")
            self.assertEqual(json.loads(fixture.receipt.read_text())["release"], fixture.old)
            self.assertEqual((fixture.storage / "originals/preserve.jpg").read_bytes(), b"original bytes")
            self.assertFalse(any("restore" in cmd for cmd in fixture.model["events"]))

    def test_failed_snapshot_restarts_unchanged_old_code_without_activation(self):
        with self.fixture(failure="backup") as fixture:
            state = manager.lifecycle()
            with self.assertRaises(manager.Refused):
                manager.transition(fixture.args, fixture.setup, fixture.user, state)
            self.assertEqual(state["operation"]["phase"], "recovered")
            self.assertEqual(fixture.current(), fixture.old)
            self.assertTrue(fixture.model["active"])
            self.assertFalse(any("activate" in cmd or "doctor" in cmd for cmd in fixture.model["events"]))
            self.assertTrue(Path(state["operation"]["snapshot"]).exists())

    def test_rollback_refuses_newer_schema_before_stopping_service(self):
        with self.fixture(new_schema=6) as fixture:
            state = manager.lifecycle()
            manager.transition(fixture.args, fixture.setup, fixture.user, state)
            fixture.model["events"].clear()
            fixture.args.action = "rollback"
            with self.assertRaises(manager.Refused):
                manager.transition(fixture.args, fixture.setup, fixture.user, state)
            self.assertTrue(fixture.model["active"])
            self.assertFalse(any(cmd[:2] == ["systemctl", "stop"] for cmd in fixture.model["events"]))

    def test_same_schema_manual_rollback_takes_fresh_snapshot_and_flips_previous(self):
        with self.fixture() as fixture:
            state = manager.lifecycle()
            manager.transition(fixture.args, fixture.setup, fixture.user, state)
            first_snapshot = state["last_snapshot"]
            fixture.args.action = "rollback"
            manager.transition(fixture.args, fixture.setup, fixture.user, state)
            self.assertEqual(fixture.current(), fixture.old)
            self.assertEqual(state["previous"], fixture.new)
            self.assertNotEqual(state["last_snapshot"], first_snapshot)
            # Toggle back from legacy code: its CLI has no checkpoint command.
            manager.transition(fixture.args, fixture.setup, fixture.user, state)
            self.assertEqual(fixture.current(), fixture.new)
            self.assertEqual(state["previous"], fixture.old)

    def test_pending_operation_blocks_new_update(self):
        with self.fixture() as fixture:
            state = {"format": "photos-lifecycle-v1", "operation": {"phase": "migrating"}}
            with self.assertRaises(manager.Refused):
                manager.transition(fixture.args, fixture.setup, fixture.user, state)
            self.assertFalse(fixture.model["events"])

    def test_changed_deployment_receipt_is_not_overwritten_after_snapshot(self):
        with self.fixture(failure="outside-change") as fixture:
            state = manager.lifecycle()
            with self.assertRaises(manager.Refused):
                manager.transition(fixture.args, fixture.setup, fixture.user, state)
            self.assertEqual(json.loads(fixture.receipt.read_text())["operator_note"], "preserve outside change")
            self.assertEqual(fixture.current(), fixture.old)
            self.assertFalse(any("activate" in cmd for cmd in fixture.model["events"]))
            self.assertTrue(state["operation"]["recovery_blocked"])

    def test_interrupted_finalization_recovers_previous_receipt_and_link_consistently(self):
        with self.fixture() as fixture:
            state = manager.lifecycle()
            real_checkpoint = manager.checkpoint
            def interrupt(state, operation, phase):
                if phase == "complete":
                    raise KeyboardInterrupt()
                return real_checkpoint(state, operation, phase)
            with patch.object(manager, "checkpoint", side_effect=interrupt):
                with self.assertRaises(KeyboardInterrupt):
                    manager.transition(fixture.args, fixture.setup, fixture.user, state)
            self.assertEqual(fixture.current(), fixture.old)
            self.assertIsNone(state["previous"])
            self.assertIsNone(manager.previous_id())
            self.assertEqual(state["operation"]["phase"], "recovered")
            manager.preflight(fixture.setup, state)


if __name__ == "__main__":
    unittest.main()
