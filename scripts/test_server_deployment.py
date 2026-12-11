import contextlib
import importlib.util
import io
import json
import os
import shutil
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("photos_deployment", Path(__file__).with_name("deploy-server.py"))
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)
SOCKETS = ["80", "[::]:80", "443", "[::]:443"]
EFFECTIVE = "server { listen 80 default_server; listen [::]:80 default_server; listen 443 ssl default_server; listen [::]:443 ssl default_server; }"
EXAMPLE = {"hostname": "photos.example.com", "probe_address": "192.0.2.10",
           "allowed_cidrs": ["192.0.2.0/24"], "access_include": "/etc/nginx/photos-access.conf",
           "tls_certificate": "/etc/letsencrypt/live/example.com/fullchain.pem",
           "tls_key": "/etc/letsencrypt/live/example.com/privkey.pem"}
FLAGS = ["--hostname", EXAMPLE["hostname"], "--probe-address", EXAMPLE["probe_address"],
         "--allow-cidr", EXAMPLE["allowed_cidrs"][0], "--access-include", EXAMPLE["access_include"],
         "--tls-certificate", EXAMPLE["tls_certificate"], "--tls-key", EXAMPLE["tls_key"]]


class ServerDeploymentTests(unittest.TestCase):
    def setUp(self):
        values = {"HOST": EXAMPLE["hostname"], "LAN": EXAMPLE["probe_address"],
                  "ACCESS": Path(EXAMPLE["access_include"]), "CERT": Path(EXAMPLE["tls_certificate"]),
                  "KEY": Path(EXAMPLE["tls_key"]), "ALLOWED_CIDRS": list(EXAMPLE["allowed_cidrs"]),
                  "CONFIG": None}
        context = patch.multiple(deploy, **values)
        context.start()
        self.addCleanup(context.stop)

    def test_deployment_values_are_passed_in_and_validation_rejects_injection(self):
        self.assertEqual(deploy.apply_config(EXAMPLE), EXAMPLE)
        self.assertEqual(deploy.current_config(), EXAMPLE)
        for changes in (
            {"hostname": "photos.example.com;return 200"},
            {"hostname": "https://photos.example.com"},
            {"hostname": "192.0.2.10"},
            {"probe_address": "127.0.0.1"},
            {"probe_address": "0.0.0.0"},
            {"allowed_cidrs": ["0.0.0.0/0"]},
            {"allowed_cidrs": ["127.0.0.0/8", "192.0.2.0/24"]},
            {"allowed_cidrs": ["198.51.100.0/24"]},
            {"access_include": "/etc/nginx/access.conf;include /secret"},
            {"tls_key": "/etc/../secret"},
            {"tls_key": "/tmp/key\ninclude /secret"},
        ):
            with self.subTest(changes=changes), self.assertRaises((deploy.Refused, ValueError)):
                deploy.validate_config(EXAMPLE | changes)
        with self.assertRaises(deploy.Refused):
            deploy.validate_config(EXAMPLE | {"unexpected": True})
        with self.assertRaises(deploy.Refused):
            deploy.apply_config(EXAMPLE | {"hostname": "other.example.com"})
        self.assertEqual(deploy.HOST, EXAMPLE["hostname"])

    def test_ipv6_passed_in_probe_is_bracketed_without_dns_or_tls_bypass(self):
        values = EXAMPLE | {"probe_address": "2001:db8:1::10", "allowed_cidrs": ["2001:db8:1::/64"]}
        deploy.apply_config(values)
        with patch.object(deploy, "run", side_effect=[
            f"301 https://{deploy.HOST}/api/v1/ready", "200", "403", "403"
        ]) as run:
            deploy.https_ready()
            self.assertIn(f"{deploy.HOST}:443:[2001:db8:1::10]", run.call_args_list[1].args[0])

    def test_private_json_config_is_supported_but_not_tracked_in_releases(self):
        with tempfile.TemporaryDirectory() as temporary:
            config = Path(temporary) / "deploy.json"
            config.write_text(json.dumps(EXAMPLE))
            config.chmod(0o600)
            with patch.object(sys, "argv", ["deploy-server.py", "--config", str(config)]), \
                    contextlib.redirect_stdout(io.StringIO()):
                deploy.main()
            self.assertEqual(deploy.CONFIG, EXAMPLE)
            config.chmod(0o644)
            with patch.object(sys, "argv", ["deploy-server.py", "--config", str(config)]):
                with self.assertRaises(deploy.Refused):
                    deploy.main()
            config.chmod(0o600)
            with patch.object(sys, "argv", ["deploy-server.py", "--config", str(config), *FLAGS]):
                with self.assertRaises(deploy.Refused):
                    deploy.main()
            config.write_text('{"hostname":"one.example.com","hostname":"two.example.com"}')
            with patch.object(sys, "argv", ["deploy-server.py", "--config", str(config)]):
                with self.assertRaises(deploy.Refused):
                    deploy.main()
        self.assertFalse(deploy.release_tool().allowed("deploy/server-config.local.json"))
        self.assertTrue(deploy.release_tool().allowed("deploy/server-config.example.json"))

    def test_first_inspection_without_settings_refuses_before_reading_nginx(self):
        with patch.object(sys, "argv", ["deploy-server.py", "inspect-nginx"]), \
                patch.object(deploy, "nginx_inventory") as inventory, \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(deploy.Refused):
                deploy.main()
            inventory.assert_not_called()

    def test_later_commands_load_private_saved_values_and_refuse_changed_inputs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            prefix = root / "app"
            prefix.mkdir()
            setup = {"id": "a" * 24}
            (prefix / "deployment-owner.json").write_text(json.dumps({"setup_id": setup["id"]}))
            state_file = root / "deployment.json"
            state = {"format": "photos-deployment-v1", "setup_id": setup["id"],
                     "release": "photos-" + "b" * 20, "routing_version": 4,
                     "access_sha256": "c" * 64, "nginx_listeners": SOCKETS,
                     "deployment_config": EXAMPLE}
            state_file.write_text(json.dumps(state))
            with patch.multiple(deploy, PREFIX=prefix, STATE=state_file), \
                    patch.object(deploy, "private_file"), patch.object(deploy, "safe_directory"):
                self.assertEqual(deploy.load_state(setup)["deployment_config"], EXAMPLE)
                self.assertEqual(deploy.CONFIG, EXAMPLE)
                state["deployment_config"] = EXAMPLE | {"hostname": "other.example.com"}
                state_file.write_text(json.dumps(state))
                with self.assertRaises(deploy.Refused):
                    deploy.load_state(setup)
                self.assertEqual(deploy.CONFIG, EXAMPLE)

    def test_default_and_unconfirmed_actions_are_local_plan_only(self):
        for action in ([], ["install"], ["start"], ["enable-proxy"], ["sandbox-check"], ["replace-staged"]):
            with self.subTest(action=action), \
                    patch.object(sys, "argv", ["deploy-server.py", *action]), \
                    patch.object(deploy, "prerequisites") as prerequisites, \
                    patch.object(deploy.subprocess, "run") as run, \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                deploy.main()
                self.assertIn("PLAN ONLY", output.getvalue())
                prerequisites.assert_not_called()
                run.assert_not_called()

    def test_cancel_does_not_create_deployment_or_run_mutations(self):
        with patch.object(sys, "argv", ["deploy-server.py", "install", "--execute", *FLAGS]), \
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
        service, site = deploy.service_text(), deploy.site_text(SOCKETS)
        self.assertIn("127.0.0.1:18088", service)
        self.assertIn("listen 80;", site)
        self.assertIn("listen [::]:80;", site)
        self.assertIn("proxy_pass http://127.0.0.1:18088;", site)
        self.assertIn("listen 443 ssl;", site)
        self.assertIn("return 301 https://photos.example.com$request_uri;", site)
        self.assertEqual(site.count("include /etc/nginx/photos-access.conf;"), 2)
        self.assertIn("ssl_certificate /etc/letsencrypt/live/example.com/fullchain.pem;", site)
        self.assertNotIn("proxy-common.conf", site)
        self.assertNotIn('Connection "upgrade"', site)
        self.assertIn("server_name photos.example.com;", site)
        self.assertIn("return 444", site)
        self.assertIn("access_log off;", site)
        self.assertIn("error_log /dev/null;", site)
        for forbidden in ("/mnt/Media", "default_server", "18089", "real_ip_header"):
            self.assertNotIn(forbidden, service + site)
        for prop in deploy.PROPERTIES:
            self.assertIn(prop, service)
        self.assertIn("ProtectSystem=strict", service)
        self.assertIn("MemoryMax=2G", service)
        self.assertNotIn("RestrictNamespaces", service)  # bubblewrap must fail closed, not be bypassed

    def test_bwrap_compatible_profile_retains_other_protections_and_matches_example(self):
        properties = dict(value.split("=", 1) for value in deploy.PROPERTIES)
        self.assertEqual(properties["ProtectKernelTunables"], "false")
        self.assertEqual(properties["ReadOnlyPaths"], "/sys")
        for key in ("NoNewPrivileges", "PrivateTmp", "PrivateDevices", "ProtectKernelModules",
                    "ProtectControlGroups", "RestrictSUIDSGID", "LockPersonality"):
            self.assertEqual(properties[key], "true")
        self.assertEqual(properties["ProtectSystem"], "strict")
        self.assertEqual(properties["ProtectHome"], "true")
        for text in (deploy.service_text(), (Path(__file__).parents[1] / "deploy/photos.service.example").read_text()):
            self.assertIn("ProtectKernelTunables=false", text)
            self.assertIn("ReadOnlyPaths=/sys", text)
            self.assertNotIn("ProtectKernelTunables=true", text)
        with patch.object(deploy, "run", return_value="") as run:
            deploy.transient(Path("/opt/test-release"), ["/bin/true"])
            self.assertIn("--property=ProtectKernelTunables=false", run.call_args.args[0])
            self.assertIn("--property=ReadOnlyPaths=/sys", run.call_args.args[0])

    def test_available_site_cannot_be_included_by_existing_configuration(self):
        for effective in (
            "include /etc/nginx/sites-enabled/*;\ninclude /etc/nginx/sites-available/*;",
            "include /etc/nginx/sites-enabled/*;\ninclude /etc/nginx/*/*.conf;",
            "include /etc/nginx/sites-enabled/*;\ninclude sites-available/photos.conf;",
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
 server { listen 443 ssl default_server; listen [::]:443 ssl default_server; }
 server { listen 8081 reuseport; }
 # listen 18089;
 server { return 200 "listen 18089;"; }
}
"""
        self.assertEqual(deploy.existing_http_listeners(effective), ["127.0.0.1:8080", "80", "[::]:80"])
        self.assertEqual(deploy.selected_listeners(["*:80", "[::]:80", "443", "[::]:443"], effective), SOCKETS)
        for selection in (None, [], ["18089"], ["443"], ["8081"], ["80 default_server"],
                          ["80; include /secret"], ["80", "0.0.0.0:80"], ["127.0.0.1:8080"]):
            with self.subTest(selection=selection), self.assertRaises(deploy.Refused):
                deploy.selected_listeners(selection, effective)
        for text in ("stream { server { listen 80; } }", "mail { server { listen 25; } }"):
            with self.assertRaises(deploy.Refused):
                deploy.existing_http_listeners(text)

    def test_inspect_nginx_is_read_only_and_needs_no_release_or_database(self):
        effective = "server { listen 80; listen [::]:80; }"
        with patch.object(sys, "argv", ["deploy-server.py", "inspect-nginx", *FLAGS]), \
                patch.object(deploy.platform, "system", return_value="Linux"), \
                patch.object(deploy.os, "geteuid", return_value=0), \
                patch.object(deploy, "nginx_inventory", return_value=(effective, "baseline")), \
                patch.object(deploy, "tls_prerequisites"), \
                patch.object(deploy, "prerequisites") as prerequisites, \
                patch.object(deploy, "save") as save, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            deploy.main()
            prerequisites.assert_not_called()
            save.assert_not_called()
            self.assertIn("--nginx-listen 80", output.getvalue())
            self.assertNotIn("18089", output.getvalue())

    def test_https_uses_hostname_sni_lan_address_and_normal_trust(self):
        with patch.object(deploy, "run", side_effect=[
            f"301 https://{deploy.HOST}/api/v1/ready", "200", "403", "403"
        ]) as run:
            deploy.https_ready()
            http, https, loopback, ipv6 = [call.args[0] for call in run.call_args_list]
            self.assertEqual(https[:2], ["curl", "--disable"])
            self.assertIn(f"{deploy.HOST}:443:192.0.2.10", https)
            self.assertIn(f"https://{deploy.HOST}/api/v1/ready", https)
            self.assertIn("--fail", https)
            self.assertIn(f"{deploy.HOST}:443:127.0.0.1", loopback)
            self.assertIn(f"{deploy.HOST}:443:[::1]", ipv6)
            for args in (http, https):
                self.assertIn("--noproxy", args)
                for unsafe in ("-k", "--insecure", "-L", "--location", "--cacert"):
                    self.assertNotIn(unsafe, args)
        with patch.object(deploy, "run", side_effect=["403 "]) as run:
            with self.assertRaises(deploy.Refused):
                deploy.https_ready()
            self.assertEqual(run.call_count, 1)

    def test_shared_access_and_certificate_checks_are_read_only_and_fail_closed(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            access, cert, key = root / "access", root / "cert", root / "key"
            access.write_text("# reviewed\nallow 192.0.2.0/24;\ndeny all;\n")
            cert.write_text("fixture cert")
            key.write_text("fixture key")
            info = SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_uid=0)
            with patch.multiple(deploy, ACCESS=access, CERT=cert, KEY=key), \
                    patch.object(Path, "stat", return_value=info), \
                    patch.object(Path, "lstat", return_value=info), \
                    patch.object(deploy, "run", return_value="") as run:
                fingerprint = deploy.tls_prerequisites()
                self.assertEqual(fingerprint, deploy.digest(access))
                self.assertIn("-checkhost", run.call_args_list[0].args[0])
                self.assertIn(deploy.HOST, run.call_args_list[0].args[0])
                self.assertIn("-checkend", run.call_args_list[1].args[0])
                self.assertIn("-verify_hostname", run.call_args_list[2].args[0])
                with self.assertRaises(deploy.Refused):
                    deploy.tls_prerequisites("0" * 64)
                access.write_text("allow 127.0.0.1; allow 192.0.2.0/24; deny all;")
                with self.assertRaises(deploy.Refused):
                    deploy.tls_prerequisites()
            self.assertEqual(key.read_text(), "fixture key")
            self.assertEqual(cert.read_text(), "fixture cert")

    def test_implicit_default_must_provably_precede_new_enabled_filename(self):
        parent = deploy.ENABLED.parent
        effective = f"""# configuration file /etc/nginx/nginx.conf:
http {{ include /etc/nginx/sites-enabled/*; }}
# configuration file {parent}/home.example.com:
server {{ listen 80; listen [::]:80; }}
server {{ listen 443 ssl; listen [::]:443 ssl; }}
"""
        self.assertEqual(deploy.selected_listeners(SOCKETS, effective), SOCKETS)
        later = effective.replace("/home.example.com:", "/zzz-later:")
        with self.assertRaises(deploy.Refused):
            deploy.selected_listeners(SOCKETS, later)
        with self.assertRaises(deploy.Refused):
            deploy.selected_listeners(SOCKETS, effective.replace(" ssl", ""))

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
                with patch.multiple(deploy, STORAGE=pilot, PREFIX=root / "app", UNIT=root / "unit",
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
                    patch.object(deploy, "STORAGE", root), \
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
            self.assertTrue(any(a.startswith("--unit=photos-task-") for a in argv))
            for prop in deploy.PROPERTIES:
                self.assertIn("--property=" + prop, argv)
            self.assertIn("--property=EnvironmentFile=/etc/photos.env", argv)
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
                patch.object(deploy, "tls_prerequisites"), patch.object(deploy, "https_ready"), \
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
            state = {"installed": True, "bootstrap_disabled": True, "nginx_baseline": "old", "nginx_listeners": SOCKETS}
            with self.controls(root, state) as (run, _, enabled, _), \
                    patch.object(deploy, "nginx_inventory", return_value=("", "changed")):
                with self.assertRaises(deploy.Refused):
                    deploy.control("enable-proxy", state, True)
                self.assertFalse(enabled.is_symlink())
                self.assertFalse(any("reload" in call.args[0] for call in run.call_args_list))

    def test_failed_nginx_test_withdraws_only_new_link_without_reload(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = {"installed": True, "bootstrap_disabled": True, "nginx_baseline": "baseline", "nginx_listeners": SOCKETS}
            unrelated = root / "other-app"
            unrelated.write_text("preserve")
            with self.controls(root, state) as (run, _, enabled, _), \
                    patch.object(deploy, "nginx_inventory", return_value=(EFFECTIVE, "baseline")):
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
                     "nginx_listeners": SOCKETS}
            with self.controls(root, state) as (run, _, enabled, site), \
                    patch.object(deploy, "nginx_inventory",
                                 return_value=(EFFECTIVE, "baseline")), \
                    patch.object(deploy, "free_port") as free, \
                    patch.object(deploy, "https_ready") as https:
                deploy.control("enable-proxy", state, True)
                self.assertEqual(os.readlink(enabled), str(site))
                free.assert_not_called()
                https.assert_called_once()
                self.assertIn(unittest.mock.call(["nginx", "-t"]), run.call_args_list)
                self.assertIn(unittest.mock.call(["systemctl", "reload", "nginx"]), run.call_args_list)

    def test_start_enables_only_photos_at_boot_after_readiness_passes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = {"installed": True}
            with self.controls(root, state) as (run, _, _, _):
                deploy.control("start", state, False)
                self.assertTrue(state["boot_enabled"])
                self.assertEqual(run.call_args.args[0], ["systemctl", "enable", "photos.service"])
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
                self.assertEqual(run.call_args.args[0], ["systemctl", "stop", "photos.service"])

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
                            "PHOTOS_DATABASE_URL": "postgresql://photos:private-password@127.0.0.1:55432/photos"}):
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
                        self.assertEqual(run.call_args.args[0], ["systemctl", "restart", "photos.service"])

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

            with patch.multiple(deploy, STORAGE=pilot, PREFIX=prefix, UNIT=unit, SITE=site,
                                BOOTSTRAP=bootstrap, STATE=state_file), \
                    patch.object(deploy, "checked_release", return_value=info), \
                    patch.object(deploy, "require_matching_coordinator"), \
                    patch.object(deploy, "environment", return_value={"PHOTOS_RESERVE_BYTES": "1"}), \
                    patch.object(deploy.shutil, "disk_usage", return_value=SimpleNamespace(free=10 * 1024**3)), \
                    patch.object(deploy, "initial_checks", return_value="baseline"), \
                    patch.object(deploy, "free_port"), patch.object(deploy, "immutable_release"), \
                    patch.object(deploy, "sandbox_smoke"), patch.object(deploy, "private_file"), \
                    patch.object(deploy, "tls_prerequisites", return_value="access-hash"), \
                    patch.object(deploy, "release_tool", return_value=SimpleNamespace(stage=stage)), \
                    patch.object(deploy, "transient", side_effect=transient) as tasks, \
                    patch.object(deploy, "run", side_effect=run) as commands, \
                    contextlib.redirect_stdout(io.StringIO()):
                deploy.install(SimpleNamespace(release=root / "source", resume=False, nginx_listen=SOCKETS),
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

    @contextlib.contextmanager
    def pending_release(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            prefix, storage = root / "app", root / "data"
            storage.mkdir()
            for name in ("state", "cache", "originals", "deploy-snapshots"):
                (storage / name).mkdir(mode=0o700)
            old_info = {"id": "photos-" + "a" * 20, "schema_version": 5}
            new_info = {"id": "photos-" + "b" * 20, "schema_version": 5}
            old = prefix / "releases" / old_info["id"]
            old.mkdir(parents=True)
            (old / "binary").write_bytes(b"original immutable release")
            source = root / "new-build"
            (source / "scripts").mkdir(parents=True)
            for name in ("deploy-server.py", "release.py"):
                shutil.copyfile(Path(__file__).with_name(name), source / "scripts" / name)
            destination = prefix / "releases" / new_info["id"]
            state = {"format": "photos-deployment-v1", "setup_id": "c" * 24,
                     "release": old_info["id"], "staged": True, "nginx_baseline": "baseline",
                     "access_sha256": "d" * 64, "routing_version": 4,
                     "nginx_listeners": SOCKETS, "deployment_config": EXAMPLE}
            def checked(directory):
                return old_info if directory == old else new_info
            def stage(directory, target):
                return Path(shutil.copytree(directory, destination))
            tool = SimpleNamespace(stage=stage)
            with patch.multiple(deploy, PREFIX=prefix, STORAGE=storage, STATE=storage / "deployment.json",
                                UNIT=root / "photos.service", SITE=root / "site", ENABLED=root / "enabled",
                                BOOTSTRAP=root / "bootstrap"), \
                    patch.object(deploy, "load_state", return_value=state), \
                    patch.object(deploy, "checked_release", side_effect=checked), \
                    patch.object(deploy, "immutable_release"), \
                    patch.object(deploy, "release_tool", return_value=tool), \
                    patch.object(deploy, "database_query", return_value="0"), \
                    patch.object(deploy, "free_port"), \
                    patch.object(deploy, "tls_prerequisites", return_value="d" * 64), \
                    patch.object(deploy, "nginx_inventory", return_value=(EFFECTIVE, "baseline")), \
                    patch.object(deploy, "run", return_value="not-found") as run, \
                    patch.object(deploy, "sandbox_versions") as versions, \
                    contextlib.redirect_stdout(io.StringIO()):
                yield SimpleNamespace(root=root, prefix=prefix, storage=storage, state=state,
                                      old=old, source=source, destination=destination,
                                      old_info=old_info, new_info=new_info, versions=versions, run=run,
                                      args=SimpleNamespace(release=source), tool=tool)

    def test_replace_staged_retains_original_release_and_only_updates_staging_receipt(self):
        with self.pending_release() as fixture:
            deploy.replace_staged(fixture.args, {})
            self.assertEqual(fixture.state["release"], fixture.new_info["id"])
            self.assertEqual(fixture.state["staged_history"], [fixture.old_info["id"]])
            self.assertTrue(fixture.state["staged_replacement"]["complete"])
            fixture.versions.assert_called_once_with(fixture.old)
            self.assertEqual((fixture.old / "binary").read_bytes(), b"original immutable release")
            self.assertTrue(fixture.destination.is_dir())
            self.assertEqual(deploy.STATE.stat().st_mode & 0o777, 0o600)
            self.assertFalse((fixture.prefix / "current").exists())
            self.assertTrue(all(call.args[0][:2] == ["systemctl", "show"] for call in fixture.run.call_args_list))

    def test_replacement_can_resume_install_with_corrected_service_profile(self):
        with self.pending_release() as fixture:
            deploy.replace_staged(fixture.args, {})
            def task(directory, command, **kwargs):
                if "init-storage" in command:
                    (fixture.storage / "originals/.photos-library").write_text("")
                elif "backup" in command:
                    Path(command[2]).mkdir()
                return ""
            with patch.object(deploy, "environment", return_value={"PHOTOS_RESERVE_BYTES": "1"}), \
                    patch.object(deploy.shutil, "disk_usage", return_value=SimpleNamespace(free=10 * 1024**3)), \
                    patch.object(deploy, "sandbox_smoke"), patch.object(deploy, "private_file"), \
                    patch.object(deploy, "transient", side_effect=task):
                deploy.install(SimpleNamespace(release=fixture.source, resume=True, nginx_listen=SOCKETS),
                               {}, SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid()))
            self.assertTrue(fixture.state["installed"])
            self.assertIn("ProtectKernelTunables=false", deploy.UNIT.read_text())
            self.assertIn("ReadOnlyPaths=/sys", deploy.UNIT.read_text())
            self.assertEqual((fixture.old / "binary").read_bytes(), b"original immutable release")

    def test_replace_staged_refuses_later_installation_state_and_any_initialization(self):
        for obstruction in ("installed", "files_intended", "cache", "state", "originals", "deploy-snapshots", "current"):
            with self.subTest(obstruction=obstruction), self.pending_release() as fixture:
                if obstruction in ("installed", "files_intended"):
                    fixture.state[obstruction] = True
                elif obstruction == "current":
                    (fixture.prefix / "current").symlink_to(fixture.old)
                else:
                    (fixture.storage / obstruction / "preserve").write_text("user work")
                with self.assertRaises(deploy.Refused):
                    deploy.replace_staged(fixture.args, {})
                fixture.versions.assert_not_called()
                self.assertEqual(fixture.state["release"], fixture.old_info["id"])
                self.assertFalse(fixture.destination.exists())

    def test_replace_staged_refuses_existing_schema_changed_baseline_and_stale_coordinator(self):
        for obstruction in ("schema", "nginx", "coordinator", "collision"):
            with self.subTest(obstruction=obstruction), self.pending_release() as fixture, contextlib.ExitStack() as stack:
                if obstruction == "schema":
                    stack.enter_context(patch.object(deploy, "database_query", return_value="1"))
                elif obstruction == "nginx":
                    stack.enter_context(patch.object(deploy, "nginx_inventory", return_value=(EFFECTIVE, "changed")))
                elif obstruction == "coordinator":
                    (fixture.source / "scripts/deploy-server.py").write_text("stale coordinator")
                else:
                    fixture.destination.mkdir()
                with self.assertRaises(deploy.Refused):
                    deploy.replace_staged(fixture.args, {})
                fixture.versions.assert_not_called()
                self.assertEqual(fixture.state["release"], fixture.old_info["id"])
                self.assertNotIn("staged_replacement", fixture.state)

    def test_failed_full_profile_check_does_not_commit_replacement_or_write_receipt(self):
        with self.pending_release() as fixture:
            fixture.versions.side_effect = deploy.Refused("sandbox remains unavailable")
            with self.assertRaises(deploy.Refused):
                deploy.replace_staged(fixture.args, {})
            self.assertFalse(deploy.STATE.exists())
            self.assertFalse(fixture.destination.exists())
            self.assertNotIn("staged_replacement", fixture.state)

    def test_failed_stage_preserves_old_target_and_requires_operator_review(self):
        with self.pending_release() as fixture:
            fixture.tool.stage = lambda *args: (_ for _ in ()).throw(deploy.Refused("stage failed"))
            with self.assertRaises(deploy.Refused):
                deploy.replace_staged(fixture.args, {})
            self.assertEqual(fixture.state["release"], fixture.old_info["id"])
            self.assertFalse(fixture.state["staged_replacement"]["complete"])
            with self.assertRaises(deploy.Refused):
                deploy.preinitialization_state(fixture.state)


if __name__ == "__main__":
    unittest.main()
