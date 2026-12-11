import contextlib
import ctypes
import errno
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(file))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sources = load("photos_source_configuration_tests", "source-roots.py")
guard = load("photos_source_guard_tests", "source-roots-guard.py")


class SourceConfigurationTests(unittest.TestCase):
    @contextlib.contextmanager
    def fixture(self, failure=None):
        deploy = sources.deploy
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            storage, prefix, family = root / "data", root / "app", root / "family"
            for path in (storage, prefix, family):
                path.mkdir(mode=0o700)
            for name in ("state", "cache", "originals", "demo-media", "deploy-snapshots"):
                (storage / name).mkdir(mode=0o700)
            (storage / "state/process.lock").touch()
            (storage / "deployment.lock").touch(mode=0o600)
            original = family / "precious.jpg"
            original.write_bytes(b"never change these original bytes")
            release = "photos-" + "a" * 20
            current = prefix / "releases" / release
            (current / "scripts").mkdir(parents=True)
            for name in ("source-roots.py", "source-roots-guard.py"):
                shutil.copyfile(Path(__file__).with_name(name), current / "scripts" / name)
            (prefix / "current").symlink_to(current)
            setup = {"id": "b" * 24}
            (storage / "setup-state.json").write_text(json.dumps(setup))
            (storage / "setup-state.json").chmod(0o600)
            receipt = {"release": release, "installed": True, "bootstrap_disabled": True, "proxy_enabled": False}
            state = storage / "deployment.json"
            state.write_text(json.dumps(receipt))
            state.chmod(0o600)
            environment, unit = root / "photos.env", root / "photos.service"
            values = {"PHOTOS_DATABASE_URL": "postgresql://photos:fixture_password@127.0.0.1:55432/photos?sslmode=disable",
                      "PHOTOS_DATABASE_SCHEMA": "photos", "PHOTOS_PG_BIN": "/usr/lib/postgresql/18/bin",
                      "PHOTOS_DATA": str(storage / "state"), "PHOTOS_CACHE": str(storage / "cache"),
                      "PHOTOS_ORIGINALS": str(storage / "originals"), "PHOTOS_INGEST_ROOTS": str(storage / "demo-media"),
                      "PHOTOS_REQUIRE_MARKER": "true", "PHOTOS_RESERVE_BYTES": "1024", "PHOTOS_CACHE_LIMIT_BYTES": "4096"}
            environment.write_text("".join(f"{key}={value}\n" for key, value in values.items()))
            environment.chmod(0o600)
            mount = {"mount": "/", "fstype": "ext4", "uuid": "ABCD-1234"}
            model = {"active": True, "events": [], "failure": failure, "registered": [str(storage / "demo-media")]}
            real_stat = Path.stat
            real_lstat = Path.lstat

            def owned(path, *args, **kwargs):
                info = real_stat(path, *args, **kwargs)
                fields = list(info)
                fields[4] = 0
                return os.stat_result(fields)

            def owned_lstat(path, *args, **kwargs):
                info = real_lstat(path, *args, **kwargs)
                fields = list(info)
                fields[4] = 0
                return os.stat_result(fields)

            def command(argv, **kwargs):
                argv = list(map(str, argv))
                model["events"].append(argv)
                if argv[:2] == ["systemctl", "show"]:
                    if "--property=FragmentPath" in argv:
                        return str(unit)
                    if "--property=DropInPaths" in argv:
                        return ""
                    if "--property=LoadState" in argv:
                        return "loaded"
                    return "inactive"
                if argv[:2] == ["systemctl", "stop"] and argv[-1] == deploy.SERVICE:
                    model["active"] = False
                if argv[:2] == ["systemctl", "start"]:
                    self.assertEqual(argv[-1], deploy.SERVICE)
                    model["active"] = True
                if argv[0] == "systemd-run":
                    if model["failure"] == "probe":
                        raise deploy.Refused("fixture probe failure")
                    if model["failure"] == "outside-edit":
                        environment.write_text(environment.read_text() + "# preserve operator edit\n")
                return ""

            def healthy(receipt):
                if model["failure"] == "health" and str(family) in environment.read_text():
                    raise deploy.Refused("fixture new-configuration health failure")

            with patch.multiple(deploy, STORAGE=storage, PREFIX=prefix, ENV=environment, UNIT=unit, STATE=state), \
                    patch.object(Path, "stat", owned), \
                    patch.object(Path, "lstat", owned_lstat), \
                    patch.object(deploy, "source_guard", return_value=guard), \
                    patch.object(guard, "mount_info", return_value=mount), \
                    patch.object(deploy, "run", side_effect=command), \
                    patch.object(deploy, "load_state", return_value=receipt), \
                    patch.object(deploy, "require_matching_coordinator"), \
                    patch.object(deploy, "database_query", side_effect=lambda *a, **kw: json.dumps(model["registered"])), \
                    patch.object(deploy, "prerequisites", return_value=(setup, SimpleNamespace(pw_uid=os.getuid()))), \
                    patch.object(sources.manager, "LIFECYCLE", storage / "update-state.json"), \
                    patch.object(sources.manager, "preflight", return_value=(receipt, {}, 6, None)), \
                    patch.object(sources.manager, "wait_healthy", side_effect=healthy), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                unit.write_text(deploy.service_text())
                unit.chmod(0o644)
                yield SimpleNamespace(root=root, family=family, current=current, receipt=receipt, setup=setup,
                                      model=model, values=values, original=original, storage=storage)

    def approve(self, t, access="read-write"):
        entry, roots = sources.candidate(str(t.family), access)
        sources.add(t.setup, t.receipt, t.current, entry, roots)
        return entry, roots

    def test_add_preserves_demo_credentials_and_originals_and_targets_only_photos(self):
        with self.fixture() as t:
            sources.preflight(t.setup)
            entry, roots = self.approve(t)
            values = sources.deploy.environment()
            self.assertEqual(values["PHOTOS_DATABASE_URL"], t.values["PHOTOS_DATABASE_URL"])
            self.assertEqual(values["PHOTOS_INGEST_ROOTS"], str(t.storage / "demo-media") + ":" + str(t.family))
            self.assertEqual(t.original.read_bytes(), b"never change these original bytes")
            self.assertEqual(json.loads(sources.journal_path().read_text())["phase"], "complete")
            self.assertFalse(sources.pending_path().exists())
            self.assertTrue(t.model["active"])
            unit = sources.deploy.UNIT.read_text()
            self.assertIn("ExecStartPre=+/usr/bin/python3 -B -I", unit)
            self.assertIn("RequiresMountsFor=" + str(t.storage) + " " + str(t.family), unit)
            properties = sources.deploy.maintenance_properties()
            self.assertIn("RequiresMountsFor=" + str(t.family), properties)
            self.assertIn(str(t.family), next(p for p in properties if p.startswith("ReadWritePaths=")))
            self.assertEqual(sources.deploy.service_text(), unit)
            for argv in t.model["events"]:
                if argv[:2] in (["systemctl", "stop"], ["systemctl", "start"]):
                    self.assertTrue(argv[-1] == "photos.service" or argv[-1].startswith("photos-roots-"))
                self.assertNotIn("nginx", argv)
                self.assertNotIn("mount", argv)
                self.assertNotIn("chmod", argv)
                self.assertNotIn("chown", argv)
                self.assertNotIn("fixture_password", " ".join(argv))
            probe = next(argv for argv in t.model["events"] if argv[0] == "systemd-run")
            self.assertIn("--probe", probe)
            self.assertIn("--runtime-device", probe)
            self.assertIn("--property=User=photos", probe)
            self.assertIn("--property=PrivateDevices=true", probe)
            t.model["events"].clear()
            sources.add(t.setup, t.receipt, t.current, entry, roots)
            self.assertFalse(t.model["events"])  # Already-approved configuration is a no-op.

    def test_read_only_approval_does_not_write_probe_and_cannot_widen_other_roots(self):
        with self.fixture() as t:
            self.approve(t, "read-only")
            properties = sources.deploy.maintenance_properties()
            self.assertIn(str(t.family), next(p for p in properties if p.startswith("ReadOnlyPaths=")))
            self.assertNotIn(str(t.family), next(p for p in properties if p.startswith("ReadWritePaths=")))
            probe = next(argv for argv in t.model["events"] if argv[0] == "systemd-run")
            self.assertNotIn("--probe", probe)
            # Explicit, probed upgrade from scan-only to operational Trash/Restore.
            self.approve(t, "read-write")
            self.assertEqual(sources.deploy.source_roots()[0]["access"], "read-write")

    def test_preview_never_restarts_or_reconfigures_or_creates_a_write_probe(self):
        with self.fixture() as t:
            before = sources.capture()
            with patch.object(sys, "argv", ["source-roots.py", "preview", "--root", str(t.family), "--access", "read-write"]):
                sources.main()
            self.assertEqual(sources.capture(), before)
            self.assertFalse(sources.journal_path().exists())
            self.assertEqual(list(t.family.iterdir()), [t.original])
            self.assertFalse(any(argv[0] == "systemd-run" or argv[:2] == ["systemctl", "stop"] for argv in t.model["events"]))

    def test_multiple_roots_extend_allowlist_without_replacing_or_removing_old_roots(self):
        with self.fixture() as t:
            self.approve(t)
            second = t.root / "second"
            second.mkdir(mode=0o700)
            entry, roots = sources.candidate(str(second), "read-only")
            sources.add(t.setup, t.receipt, t.current, entry, roots)
            self.assertEqual(sources.deploy.environment()["PHOTOS_INGEST_ROOTS"],
                             ":".join([str(t.storage / "demo-media"), str(t.family), str(second)]))

    def test_missing_symlinked_overlapping_and_system_roots_are_refused(self):
        with self.fixture() as t:
            self.approve(t)
            child = t.family / "nested"
            child.mkdir()
            link = t.root / "link"
            link.symlink_to(t.family)
            for path in (t.root / "missing", link, child, t.storage, t.storage / "originals"):
                with self.subTest(path=path), self.assertRaises((sources.Refused, RuntimeError)):
                    sources.candidate(str(path), "read-write")
            for text in ("/", "/etc", "/proc", "/mnt/source;bad", "/mnt/../etc", "/mnt/has space"):
                with self.subTest(path=text), self.assertRaises((sources.Refused, RuntimeError)):
                    sources.deploy.validate_source_roots([{"path": text, "access": "read-write",
                                                          "mount": "/", "fstype": "ext4", "uuid": "ABCD-1234"}])

    def test_wrong_or_missing_mount_fails_closed_without_config_rewrite(self):
        with self.fixture() as t:
            self.approve(t)
            before = sources.capture()
            with patch.object(guard, "mount_info", return_value={"mount": "/", "fstype": "ext4", "uuid": "DIFFERENT"}):
                with self.assertRaises(sources.Refused):
                    sources.deploy.verify_source_mounts()
                with self.assertRaises(sources.Refused):
                    sources.candidate(str(t.family), "read-write")
            self.assertEqual(sources.capture(), before)

    def test_probe_failure_stops_only_its_task_and_does_not_stop_photos(self):
        with self.fixture("probe") as t:
            before = sources.capture()
            with self.assertRaises(sources.Refused):
                self.approve(t)
            self.assertEqual(sources.capture(), before)
            self.assertEqual(json.loads(sources.journal_path().read_text())["phase"], "recovered")
            self.assertTrue(t.model["active"])
            self.assertFalse(any(argv[:3] == ["systemctl", "stop", "photos.service"] for argv in t.model["events"]))
            self.assertTrue(any(argv[:2] == ["systemctl", "stop"] and argv[-1].startswith("photos-roots-") for argv in t.model["events"]))

    def test_failed_health_restores_old_configuration_and_preserves_originals(self):
        with self.fixture("health") as t:
            before = sources.capture()
            with self.assertRaises(sources.Refused):
                self.approve(t)
            self.assertEqual(sources.capture(), before)
            self.assertTrue(t.model["active"])
            self.assertFalse(sources.pending_path().exists())
            self.assertEqual(t.original.read_bytes(), b"never change these original bytes")

    def test_interrupted_install_is_journaled_blocks_updates_and_can_recover(self):
        with self.fixture() as t:
            before = sources.capture()
            def interrupt(operation, target):
                self.assertEqual(target, "after")
                for key in ("guard", "unit"):
                    sources.write(sources.files()[key], operation["after"][key], 0o644)
                raise KeyboardInterrupt()
            with patch.object(sources, "replace_files", side_effect=interrupt), \
                    patch.object(sources, "recover", side_effect=sources.Refused("simulate killed supervisor")):
                with self.assertRaises(KeyboardInterrupt):
                    self.approve(t)
            self.assertTrue(sources.pending_path().exists())
            with self.assertRaises(sources.Refused):
                sources.deploy.environment()
            self.assertFalse(t.model["active"])
            sources.recover(t.setup)
            self.assertEqual(sources.capture(), before)
            self.assertTrue(t.model["active"])
            self.assertFalse(sources.pending_path().exists())

    def test_external_edits_are_never_discarded(self):
        with self.fixture("outside-edit") as t:
            with self.assertRaises(sources.Refused):
                self.approve(t)
            self.assertIn("# preserve operator edit", sources.deploy.ENV.read_text())
            self.assertTrue(json.loads(sources.journal_path().read_text())["recovery_blocked"])
            self.assertTrue(t.model["active"])  # No service/config change had begun.

    def test_rollback_refuses_registered_new_sources_but_finish_can_recover(self):
        with self.fixture("health") as t:
            t.model["registered"].append(str(t.family))
            with self.assertRaises(sources.Refused):
                self.approve(t)
            self.assertFalse(t.model["active"])
            self.assertTrue(sources.pending_path().exists())
            self.assertIn(str(t.family), sources.deploy.ENV.read_text())
            t.model["failure"] = None
            sources.recover(t.setup, finish=True)
            self.assertTrue(t.model["active"])
            self.assertIn(str(t.family), sources.deploy.environment()["PHOTOS_INGEST_ROOTS"])
            self.assertFalse(sources.pending_path().exists())

    def test_unrecorded_environment_changes_are_still_refused(self):
        with self.fixture() as t:
            self.assertEqual(sources.deploy.source_roots(), [])
            sources.deploy.ENV.write_text(sources.deploy.ENV.read_text().replace(str(t.storage / "demo-media"), str(t.family)))
            with self.assertRaises(sources.Refused):
                sources.deploy.environment()

    def test_restrictive_operator_umask_keeps_guard_readable_and_credentials_private(self):
        with self.fixture() as t:
            previous = os.umask(0o077)
            try:
                self.approve(t)
            finally:
                os.umask(previous)
            self.assertEqual(sources.files()["guard"].stat().st_mode & 0o777, 0o644)
            self.assertEqual(sources.files()["unit"].stat().st_mode & 0o777, 0o644)
            for key in ("roots", "environment"):
                self.assertEqual(sources.files()[key].stat().st_mode & 0o777, 0o600)

    def test_backup_task_inherits_the_same_roots_and_read_only_policy(self):
        with self.fixture() as t:
            self.approve(t, "read-only")
            t.model["events"].clear()
            operation = {"id": "c" * 16}
            sources.manager.task({"format": "photos-lifecycle-v1"}, operation, t.current, ["/bin/true"], "backup", timeout=60)
            task = next(argv for argv in t.model["events"] if argv[0] == "systemd-run")
            self.assertIn("--property=RequiresMountsFor=" + str(t.family), task)
            ro = next(value for value in task if value.startswith("--property=ReadOnlyPaths="))
            rw = next(value for value in task if value.startswith("--property=ReadWritePaths="))
            self.assertIn(str(t.family), ro)
            self.assertNotIn(str(t.family), rw)

    def test_malformed_recovery_record_never_stops_or_edits_a_service(self):
        with self.fixture() as t:
            before = sources.capture()
            record = {"format": "photos-source-operation-v1", "id": "c" * 16,
                      "phase": "installing", "before": {}, "after": {}}
            sources.write(sources.journal_path(), json.dumps(record))
            with self.assertRaises(sources.Refused):
                sources.recover(t.setup)
            self.assertEqual(sources.capture(), before)
            self.assertFalse(t.model["events"])


class SourceGuardTests(unittest.TestCase):
    def entry(self, root):
        return {"path": str(root), "access": "read-write", "mount": "/", "fstype": "ext4", "uuid": "ABCD-1234"}

    def test_guard_rejects_host_uuid_change_but_handles_runtime_bind_namespace(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            entry = self.entry(root)
            with patch.object(guard, "mount_info", return_value={"mount": str(root), "fstype": "ext4", "uuid": None}):
                with self.assertRaises(RuntimeError):
                    guard.check(entry)
                guard.check(entry, runtime_device=root.stat().st_dev)
                with self.assertRaises(RuntimeError):
                    guard.check(entry, runtime_device=root.stat().st_dev + 1)

    def test_host_subdirectory_bind_is_refused_but_runtime_bind_metadata_can_be_read(self):
        output = json.dumps({"filesystems": [{"target": "/mnt/alias", "fstype": "ext4",
                                             "uuid": "ABCD-1234", "fsroot": "/etc"}]})
        with patch.object(guard.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output)):
            with self.assertRaises(RuntimeError):
                guard.mount_info(Path("/mnt/alias"))
            self.assertEqual(guard.mount_info(Path("/mnt/alias"), allow_bind=True)["fstype"], "ext4")

    def test_probe_checks_flush_collision_rename_restore_and_removes_only_fixture(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            original = root / "family.jpg"
            original.write_bytes(b"never modify the original")
            moves = []
            def rename(fd1, source, fd2, destination, flags):
                self.assertEqual((fd1, fd2, flags), (-100, -100, 1))
                source, destination = Path(os.fsdecode(source)), Path(os.fsdecode(destination))
                moves.append((source.name, destination.name))
                if destination.exists():
                    ctypes.set_errno(errno.EEXIST)
                    return -1
                source.rename(destination)
                return 0
            with patch.object(guard, "mount_info", return_value={"mount": "/", "fstype": "ext4", "uuid": "ABCD-1234"}), \
                    patch.object(guard.ctypes, "CDLL", return_value=SimpleNamespace(renameat2=rename)), \
                    contextlib.redirect_stdout(io.StringIO()):
                guard.probe(self.entry(root))
            self.assertEqual(moves, [("original.bin", "collision.bin"), ("original.bin", "trash.bin"), ("trash.bin", "original.bin")])
            self.assertEqual(list(root.iterdir()), [original])
            self.assertEqual(original.read_bytes(), b"never modify the original")

    def test_pending_flag_blocks_service_guard_without_any_source_access(self):
        with tempfile.TemporaryDirectory() as temporary:
            flag = Path(temporary) / "pending"
            flag.touch()
            with patch.object(sys, "argv", ["guard", "--spec", guard.encode([]), "--pending", str(flag)]), \
                    patch.object(guard, "check") as check:
                with self.assertRaises(RuntimeError):
                    guard.main()
                check.assert_not_called()

    def test_probe_failure_preserves_unexpected_files_and_all_originals(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            original = root / "original.jpg"
            original.write_bytes(b"keep original")
            def unsupported(*args):
                fixture = next(root.glob(".photos-root-check-*"))
                (fixture / "unexpected.jpg").write_bytes(b"preserve user work")
                ctypes.set_errno(errno.EOPNOTSUPP)
                return -1
            with patch.object(guard, "mount_info", return_value={"mount": "/", "fstype": "ext4", "uuid": "ABCD-1234"}), \
                    patch.object(guard.ctypes, "CDLL", return_value=SimpleNamespace(renameat2=unsupported)), \
                    contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(RuntimeError):
                    guard.probe(self.entry(root))
            fixture = next(root.glob(".photos-root-check-*"))
            self.assertEqual((fixture / "unexpected.jpg").read_bytes(), b"preserve user work")
            self.assertEqual(original.read_bytes(), b"keep original")


if __name__ == "__main__":
    unittest.main()
