import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("pilot_deployment", Path(__file__).with_name("deploy-server-pilot.py"))
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)


class ServerDeploymentTests(unittest.TestCase):
    def test_default_and_unconfirmed_actions_are_local_plan_only(self):
        for action in ([], ["install"], ["start"], ["enable-proxy"]):
            with self.subTest(action=action), \
                    patch.object(sys, "argv", ["deploy-server-pilot.py", *action]), \
                    patch.object(deploy, "prerequisites") as prerequisites, \
                    patch.object(deploy.subprocess, "run") as run, \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                deploy.main()
                self.assertIn("PLAN ONLY", output.getvalue())
                prerequisites.assert_not_called()
                run.assert_not_called()

    def test_cancel_does_not_create_deployment_or_run_mutations(self):
        with patch.object(sys, "argv", ["deploy-server-pilot.py", "install", "--execute"]), \
                patch.object(deploy, "prerequisites", return_value=({}, None)), \
                patch.object(sys.stdin, "isatty", return_value=True), \
                patch("builtins.input", return_value="no"), \
                patch.object(deploy, "install") as install, \
                patch.object(deploy.os, "open") as opened, \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(deploy.Refused):
                deploy.main()
            install.assert_not_called()
            opened.assert_not_called()

    def test_configs_are_isolated_and_match_transient_security_properties(self):
        service, site = deploy.service_text(), deploy.site_text(["80", "[::]:80"])
        self.assertIn("127.0.0.1:18088", service)
        self.assertIn("listen 80;", site)
        self.assertIn("listen [::]:80;", site)
        self.assertIn("proxy_pass http://127.0.0.1:18088;", site)
        self.assertIn("server_name photos.huckaby.family;", site)
        self.assertIn("return 444", site)
        self.assertIn("access_log off;", site)
        self.assertIn("error_log /dev/null;", site)
        for forbidden in ("/mnt/Media", "default_server", "18089", "listen 443", "real_ip_header"):
            self.assertNotIn(forbidden, service + site)
        for prop in deploy.PROPERTIES:
            self.assertIn(prop, service)
        self.assertIn("ProtectSystem=strict", service)
        self.assertIn("MemoryMax=2G", service)
        self.assertNotIn("RestrictNamespaces", service)  # bubblewrap must fail closed, not be bypassed

    def test_available_site_cannot_be_included_by_existing_configuration(self):
        for effective in (
            "include /etc/nginx/sites-enabled/*;\ninclude /etc/nginx/sites-available/*;",
            "include /etc/nginx/sites-enabled/*;\ninclude /etc/nginx/*/*.conf;",
            "include /etc/nginx/sites-enabled/*;\ninclude sites-available/photos-pilot.conf;",
            "include $dynamic/*.conf;",
        ):
            with self.subTest(effective=effective), \
                    patch.object(deploy, "safe_directory"), \
                    patch.object(deploy, "run", side_effect=["", effective]):
                with self.assertRaises(deploy.Refused):
                    deploy.nginx_inventory()
        with patch.object(deploy, "safe_directory"), \
                patch.object(deploy, "run", side_effect=["", "include /etc/nginx/sites-enabled/*;"]):
            self.assertEqual(len(deploy.nginx_inventory()[1]), 64)

    def test_listener_inspection_and_selection_do_not_guess_new_sockets(self):
        effective = """
http {
 server { listen 80 default_server; listen [::]:80 default_server; }
 server { listen 0.0.0.0:80; listen 127.0.0.1:8080; }
 server { listen 443 ssl; listen [::]:443 ssl; }
 server { listen 8081 reuseport; }
 # listen 18089;
 server { return 200 "listen 18089;"; }
}
"""
        self.assertEqual(deploy.existing_http_listeners(effective), ["127.0.0.1:8080", "80", "[::]:80"])
        self.assertEqual(deploy.selected_listeners(["*:80", "[::]:80"], effective), ["80", "[::]:80"])
        for selection in (None, [], ["18089"], ["443"], ["8081"], ["80 default_server"],
                          ["80; include /secret"], ["80", "0.0.0.0:80"], ["127.0.0.1:8080"]):
            with self.subTest(selection=selection), self.assertRaises(deploy.Refused):
                deploy.selected_listeners(selection, effective)
        for text in ("stream { server { listen 80; } }", "mail { server { listen 25; } }"):
            with self.assertRaises(deploy.Refused):
                deploy.existing_http_listeners(text)

    def test_inspect_nginx_is_read_only_and_needs_no_release_or_database(self):
        effective = "server { listen 80; listen [::]:80; }"
        with patch.object(sys, "argv", ["deploy-server-pilot.py", "inspect-nginx"]), \
                patch.object(deploy.platform, "system", return_value="Linux"), \
                patch.object(deploy.os, "geteuid", return_value=0), \
                patch.object(deploy, "nginx_inventory", return_value=(effective, "baseline")), \
                patch.object(deploy, "prerequisites") as prerequisites, \
                patch.object(deploy, "save") as save, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            deploy.main()
            prerequisites.assert_not_called()
            save.assert_not_called()
            self.assertIn("--nginx-listen 80", output.getvalue())
            self.assertNotIn("18089", output.getvalue())

    def test_initial_collision_never_overwrites_existing_service(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            unit = root / "existing.service"
            unit.write_text("another application")
            with patch.object(deploy, "PREFIX", root / "new"), \
                    patch.object(deploy, "UNIT", unit), \
                    patch.object(deploy, "safe_directory"), \
                    patch.object(deploy, "run") as run:
                with self.assertRaises(deploy.Refused):
                    deploy.initial_checks(["80"])
                run.assert_not_called()
                self.assertEqual(unit.read_text(), "another application")

    def test_occupied_port_is_refused_without_stopping_anything(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            with self.assertRaises(deploy.Refused):
                deploy.free_port(listener.getsockname()[1])

    def test_first_install_refuses_existing_runtime_data_or_catalog(self):
        for existing_data in (False, True):
            with self.subTest(existing_data=existing_data), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                pilot = root / "pilot"
                (pilot / "state").mkdir(parents=True)
                (pilot / "originals").mkdir()
                if existing_data:
                    (pilot / "state/catalog").write_text("user work")
                with patch.multiple(deploy, PILOT=pilot, PREFIX=root / "app", UNIT=root / "unit",
                                    SITE=root / "site", ENABLED=root / "enabled", BOOTSTRAP=root / "bootstrap"), \
                        patch.object(deploy, "safe_directory"), \
                        patch.object(deploy, "database_query", return_value="1") as query, \
                        patch.object(deploy, "run") as run:
                    with self.assertRaises(deploy.Refused):
                        deploy.initial_checks(["80"])
                    run.assert_not_called()
                    if existing_data:
                        query.assert_not_called()
                        self.assertEqual((pilot / "state/catalog").read_text(), "user work")

    def test_private_files_are_exclusive_and_diagnostics_not_printed(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            path = root / "private"
            deploy.new_file(path, "secret")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                deploy.new_file(path, "replace")
            result = subprocess.CompletedProcess(["tool"], 1, "private stdout", "private stderr")
            with patch.object(deploy, "DIAGNOSTICS", True), \
                    patch.object(deploy, "PILOT", root), \
                    patch.object(deploy.subprocess, "run", return_value=result):
                with self.assertRaises(deploy.Refused) as error:
                    deploy.run(["tool"])
                self.assertNotIn("private stdout", str(error.exception))
                reports = list(root.glob("deployment-error-*"))
                self.assertEqual(len(reports), 1)
                self.assertEqual(reports[0].stat().st_mode & 0o777, 0o600)
                self.assertIn("private stderr", reports[0].read_text())

    def test_transient_tasks_use_only_unique_photos_units_and_service_limits(self):
        with patch.object(deploy, "run", return_value="ok") as run:
            deploy.transient(Path("/opt/test-release"), ["/opt/test-release/bin/photos", "doctor"])
            argv = run.call_args.args[0]
            self.assertIn("systemd-run", argv)
            self.assertTrue(any(a.startswith("--unit=photos-pilot-task-") for a in argv))
            for prop in deploy.PROPERTIES:
                self.assertIn("--property=" + prop, argv)
            self.assertIn("--property=EnvironmentFile=/etc/photos-pilot.env", argv)
            self.assertNotIn("shell", argv)

    @contextlib.contextmanager
    def controls(self, root, state, *, dropins=""):
        unit = root / "photos.service"
        site = root / "photos.conf"
        enabled = root / "enabled"

        def command(argv, **kwargs):
            if "--property=FragmentPath" in argv:
                return str(unit)
            if "--property=DropInPaths" in argv:
                return dropins
            return ""

        with patch.object(deploy, "UNIT", unit), patch.object(deploy, "SITE", site), \
                patch.object(deploy, "ENABLED", enabled), \
                patch.object(deploy, "verify_owned", return_value=root / "release"), \
                patch.object(deploy, "run", side_effect=command) as run, \
                patch.object(deploy, "ready"), patch.object(deploy, "free_port"), \
                patch.object(deploy, "save") as save, \
                patch.object(deploy, "sandbox_smoke"), patch.object(deploy, "wait_ready"), \
                contextlib.redirect_stdout(io.StringIO()):
            yield run, save, enabled, site

    def test_proxy_requires_ingress_confirmation_and_finished_bootstrap(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for confirmed, finished in ((False, True), (True, False)):
                state = {"installed": True, "bootstrap_disabled": finished}
                with self.controls(root, state) as (run, _, enabled, _):
                    with self.assertRaises(deploy.Refused):
                        deploy.control("enable-proxy", state, confirmed)
                    self.assertFalse(enabled.exists())
                    self.assertFalse(any(call.args[0][:2] == ["systemctl", "reload"] for call in run.call_args_list))

    def test_changed_nginx_baseline_prevents_any_enabled_link_or_reload(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = {"installed": True, "bootstrap_disabled": True, "nginx_baseline": "old", "nginx_listeners": ["80"]}
            with self.controls(root, state) as (run, _, enabled, _), \
                    patch.object(deploy, "nginx_inventory", return_value=("", "changed")):
                with self.assertRaises(deploy.Refused):
                    deploy.control("enable-proxy", state, True)
                self.assertFalse(enabled.is_symlink())
                self.assertFalse(any("reload" in call.args[0] for call in run.call_args_list))

    def test_failed_nginx_test_withdraws_only_new_link_without_reload(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = {"installed": True, "bootstrap_disabled": True, "nginx_baseline": "baseline", "nginx_listeners": ["80"]}
            unrelated = root / "other-app"
            unrelated.write_text("preserve")
            with self.controls(root, state) as (run, _, enabled, _), \
                    patch.object(deploy, "nginx_inventory", return_value=("server { listen 80 default_server; }", "baseline")):
                original = run.side_effect

                def failed_test(argv, **kwargs):
                    if argv == ["nginx", "-t"]:
                        raise deploy.Refused("invalid config")
                    return original(argv, **kwargs)

                run.side_effect = failed_test
                with self.assertRaises(deploy.Refused):
                    deploy.control("enable-proxy", state, True)
                self.assertFalse(enabled.is_symlink())
                self.assertEqual(unrelated.read_text(), "preserve")
                self.assertFalse(any("reload" in call.args[0] for call in run.call_args_list))

    def test_proxy_uses_existing_listener_and_never_checks_it_as_a_free_port(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = {"installed": True, "bootstrap_disabled": True, "nginx_baseline": "baseline",
                     "nginx_listeners": ["80", "[::]:80"]}
            with self.controls(root, state) as (run, _, enabled, site), \
                    patch.object(deploy, "nginx_inventory",
                                 return_value=("server { listen 80 default_server; listen [::]:80 default_server; }", "baseline")), \
                    patch.object(deploy, "free_port") as free, \
                    patch.object(deploy, "ready") as ready:
                deploy.control("enable-proxy", state, True)
                self.assertEqual(os.readlink(enabled), str(site))
                free.assert_not_called()
                self.assertIn(unittest.mock.call(80, deploy.HOST, "127.0.0.1"), ready.call_args_list)
                self.assertIn(unittest.mock.call(80, deploy.HOST, "::1"), ready.call_args_list)
                self.assertIn(unittest.mock.call(["nginx", "-t"]), run.call_args_list)
                self.assertIn(unittest.mock.call(["systemctl", "reload", "nginx"]), run.call_args_list)

    def test_start_enables_only_photos_at_boot_after_readiness_passes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = {"installed": True}
            with self.controls(root, state) as (run, _, _, _):
                deploy.control("start", state, False)
                self.assertTrue(state["boot_enabled"])
                self.assertEqual(run.call_args.args[0], ["systemctl", "enable", "photos-pilot.service"])
            with self.controls(root, state) as (run, _, _, _), \
                    patch.object(deploy, "wait_ready", side_effect=deploy.Refused("unhealthy")):
                with self.assertRaises(deploy.Refused):
                    deploy.control("start", state, False)
                self.assertFalse(any("enable" in call.args[0] for call in run.call_args_list))

    def test_stop_refuses_dropins_and_targets_only_dedicated_service(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = {"installed": True}
            with self.controls(root, state, dropins="/etc/something") as (run, _, _, _):
                with self.assertRaises(deploy.Refused):
                    deploy.control("stop", state, False)
                self.assertFalse(any("stop" in call.args[0] for call in run.call_args_list))
            with self.controls(root, state) as (run, _, _, _):
                deploy.control("stop", state, False)
                self.assertEqual(run.call_args.args[0], ["systemctl", "stop", "photos-pilot.service"])

    def test_proxy_withdrawal_refuses_foreign_link(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = {"installed": True, "proxy_intended": True}
            with self.controls(root, state) as (run, _, enabled, _):
                enabled.symlink_to(root / "another-site")
                with self.assertRaises(deploy.Refused):
                    deploy.control("disable-proxy", state, False)
                self.assertTrue(enabled.is_symlink())
                self.assertFalse(any("reload" in call.args[0] for call in run.call_args_list))

    def test_no_secret_followed_on_readiness_redirect(self):
        self.assertIsNone(deploy.NoRedirect().redirect_request(None, None, 302, "", {}, "https://elsewhere.invalid"))

    def test_bootstrap_requires_admin_and_restarts_only_photos_without_secret_argv(self):
        for count in ("0", "1"):
            with self.subTest(count=count), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                bootstrap = root / "bootstrap.env"
                bootstrap.write_text("PHOTOS_BOOTSTRAP_TOKEN=private-token\n")
                state = {"installed": True}
                with self.controls(root, state) as (run, _, _, _), \
                        patch.object(deploy, "BOOTSTRAP", bootstrap), \
                        patch.object(deploy, "environment", return_value={
                            "PHOTOS_DATABASE_URL": "postgresql://photos_pilot:private-password@127.0.0.1:55432/photos_pilot"}):
                    original = run.side_effect

                    def query(argv, **kwargs):
                        if str(argv[0]).endswith("/psql"):
                            self.assertEqual(kwargs["env"]["PGPASSWORD"], "private-password")
                            self.assertNotIn("private-password", " ".join(argv))
                            return count
                        return original(argv, **kwargs)

                    run.side_effect = query
                    if count == "0":
                        with self.assertRaises(deploy.Refused):
                            deploy.control("finish-bootstrap", state, False)
                        self.assertTrue(bootstrap.exists())
                        self.assertFalse(any("restart" in call.args[0] for call in run.call_args_list))
                    else:
                        deploy.control("finish-bootstrap", state, False)
                        self.assertFalse(bootstrap.exists())
                        self.assertEqual(bootstrap.with_name("bootstrap.env.disabled").read_text(),
                                         "PHOTOS_BOOTSTRAP_TOKEN=private-token\n")
                        self.assertTrue(state["bootstrap_disabled"])
                        self.assertEqual(run.call_args.args[0], ["systemctl", "restart", "photos-pilot.service"])

    def test_install_sequence_uses_only_disposable_paths_and_never_starts_or_reloads(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            pilot = root / "pilot"
            pilot.mkdir()
            (pilot / "originals").mkdir()
            prefix = root / "app"
            unit, site, bootstrap = root / "service", root / "site", root / "bootstrap"
            state_file = pilot / "deployment.json"
            info = {"id": "photos-" + "a" * 20, "schema_version": 5}

            def stage(source, destination):
                result = destination / "releases" / info["id"]
                result.mkdir(parents=True)
                return result

            def transient(directory, command, **kwargs):
                if "init-storage" in command:
                    (pilot / "originals/.photos-library").write_text("")
                if "backup" in command:
                    Path(command[2]).mkdir()
                return ""

            def run(argv, **kwargs):
                if "--property=LoadState" in argv:
                    return "not-found"
                return "inactive" if "--property=ActiveState" in argv else ""

            with patch.multiple(deploy, PILOT=pilot, PREFIX=prefix, UNIT=unit, SITE=site,
                                BOOTSTRAP=bootstrap, STATE=state_file), \
                    patch.object(deploy, "checked_release", return_value=info), \
                    patch.object(deploy, "environment", return_value={"PHOTOS_RESERVE_BYTES": "1"}), \
                    patch.object(deploy.shutil, "disk_usage", return_value=SimpleNamespace(free=10 * 1024**3)), \
                    patch.object(deploy, "initial_checks", return_value="baseline"), \
                    patch.object(deploy, "free_port"), patch.object(deploy, "immutable_release"), \
                    patch.object(deploy, "sandbox_smoke"), patch.object(deploy, "private_file"), \
                    patch.object(deploy, "release_tool", return_value=SimpleNamespace(stage=stage)), \
                    patch.object(deploy, "transient", side_effect=transient) as tasks, \
                    patch.object(deploy, "run", side_effect=run) as commands, \
                    contextlib.redirect_stdout(io.StringIO()):
                deploy.install(SimpleNamespace(release=root / "source", resume=False, nginx_listen=["80"]),
                               {"id": "b" * 24}, SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid()))
            self.assertTrue(json.loads(state_file.read_text())["installed"])
            self.assertTrue(unit.is_file())
            self.assertTrue(site.is_file())
            self.assertEqual(bootstrap.stat().st_mode & 0o777, 0o600)
            self.assertEqual([call.args[1][1] for call in tasks.call_args_list], ["init-storage", "doctor", "backup"])
            argv = [call.args[0] for call in commands.call_args_list]
            self.assertFalse(any(cmd[:2] in (["systemctl", "start"], ["systemctl", "restart"],
                                            ["systemctl", "reload"], ["systemctl", "enable"]) for cmd in argv))
            self.assertFalse(any("apt-get" in cmd or "pg_ctlcluster" in cmd for cmd in argv))


if __name__ == "__main__":
    unittest.main()
