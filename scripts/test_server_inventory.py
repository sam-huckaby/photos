import importlib.util
import os
from pathlib import Path
import subprocess
import shlex
import sys
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("server_inventory", Path(__file__).with_name("server-inventory.py"))
inventory = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inventory)


class ServerInventoryTests(unittest.TestCase):
    def test_host_and_ssh_options_do_not_allow_command_or_password_injection(self):
        for host in ["server", "operator@192.0.2.10", "operator@2001:db8::1", "operator@[::1]"]:
            self.assertIn(inventory.validate_host(host), inventory.ssh_command(host))
        for host in ["-oProxyCommand=bad", "host; touch something", "user:password@host", "user@host -p 22", "a@b@c", "ssh://host", "sam@[::1", "fe80::1%eth0;bad"]:
            with self.assertRaises(ValueError):
                inventory.ssh_command(host)
        command = inventory.ssh_command("server", 2222)
        self.assertIn("StrictHostKeyChecking=ask", command)
        self.assertIn("ForwardAgent=no", command)
        self.assertIn("RemoteCommand=none", command)
        self.assertEqual(command[-1], "env -u BASH_ENV -u ENV bash --noprofile --norc -s")

    def test_redaction_and_control_sequences(self):
        text = "\x1b[31mhello\x1b[0m\x00 password=secret token='private value' smb://user:pw@host/share Bearer abc_123\nAuthorization: Basic PRIVATE_BASIC\nAuthorization: Bearer PRIVATE_BEARER\n"
        cleaned = inventory.redact(text)
        for value in ["\x1b", "\x00", "=secret", "private value", "user:pw", "abc_123", "PRIVATE_BASIC", "PRIVATE_BEARER"]:
            self.assertNotIn(value, cleaned)
        self.assertIn("host/share", cleaned)

    def test_remote_script_has_valid_bash_syntax_without_executing_it(self):
        result = subprocess.run(["bash", "-n"], input=inventory.COLLECTOR, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ps -eo pid,user,comm,pcpu,pmem,rss", inventory.COLLECTOR)
        self.assertIn("docker --host unix:///var/run/docker.sock ps", inventory.COLLECTOR)

    def test_mount_option_filter_excludes_credentials_using_only_a_fixture(self):
        block = inventory.COLLECTOR.split("probe '/mnt/Media selected filesystem flags only' ", 1)[1].split("\nprobe ", 1)[0]
        script = shlex.split(block.replace("\\\n", " "))[-1]
        fixture = "findmnt() { printf '%s\\n' 'rw,uid=1000,relatime,password=PRIVATE,credentials=/private/file'; }; "
        result = subprocess.run(["bash", "--noprofile", "--norc", "-c", fixture + script], text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("uid=1000", result.stdout)
        self.assertNotIn("PRIVATE", result.stdout)
        self.assertNotIn("/private/file", result.stdout)

    def test_only_a_complete_collector_result_is_success_and_report_is_private(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            with patch.object(inventory, "ROOT", root), patch.object(inventory, "REPORTS", root / "data/reports"):
                output = inventory.report_path()
                # Local fixture subprocess only: no SSH/server access in tests.
                command = [sys.executable, "-c", "import sys; sys.stdin.read(); print('password=private'); print('=== INVENTORY COMPLETE ===')"]
                self.assertEqual(inventory.collect(command, output), 0)
                self.assertEqual(output.stat().st_mode & 0o777, 0o600)
                self.assertNotIn("password=private", output.read_text())
                with self.assertRaises(FileExistsError):
                    inventory.collect(command, output)
                incomplete = inventory.report_path()
                self.assertEqual(inventory.collect([sys.executable, "-c", "import sys; sys.stdin.read(); print('partial')"], incomplete), 1)
                with self.assertRaises(ValueError):
                    inventory.report_path(root / "outside.txt")

    def test_timeout_is_recorded_as_incomplete(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "report.txt"
            command = [sys.executable, "-c", "import sys,time; sys.stdin.read(); print('partial',flush=True); time.sleep(10)"]
            self.assertEqual(inventory.collect(command, output, seconds=.1), 2)
            self.assertIn("overall timeout", output.read_text())


if __name__ == "__main__":
    unittest.main()
