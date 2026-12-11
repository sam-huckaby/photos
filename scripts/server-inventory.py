#!/usr/bin/env python3
"""One-shot, read-only SSH inventory. Saves a private report locally, not remotely.

Run interactively: SSH handles passwords, keys, MFA and host-key verification.
No sudo, installs, database queries, media scans or remote temporary files.
"""
import argparse
import datetime
import ipaddress
import os
from pathlib import Path
import re
import secrets
import shlex
import subprocess
import sys
import unicodedata

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "data/server-inventory"
COMPLETE = "=== INVENTORY COMPLETE ==="

COLLECTOR = r'''#!/usr/bin/env bash
# Deliberately no set -e: missing tools/permissions are useful inventory results.
export PATH=/usr/sbin:/usr/bin:/sbin:/bin:/usr/local/bin
export LC_ALL=C LANG=C SYSTEMD_COLORS=0 SYSTEMD_PAGER=cat PAGER=cat
set -o pipefail
export SHELLOPTS
trap 'exit 130' HUP INT TERM
printf 'Photos server inventory v1\n'
printf 'UTC: '; date -u '+%Y-%m-%dT%H:%M:%SZ'
printf 'Read-only probes. No sudo, installs, SQL, config dumps, logs or media scans.\n'
printf 'Each probe is limited to 8 seconds and 24576 output bytes.\n'
printf 'Missing/denied/timed-out probes do not imply that the service is absent.\n'

probe() {
    local label="$1"; shift
    printf '\n## %s\n' "$label"
    if ! command -v "$1" >/dev/null 2>&1; then
        printf '[unavailable executable: %s]\n' "$1"
        return
    fi
    if ! command -v timeout >/dev/null 2>&1 || ! command -v head >/dev/null 2>&1; then
        printf '[skipped: bounded probes require timeout and head; nothing was installed]\n'
        return
    fi
    timeout -k 2 8 "$@" 2>&1 | head -c 24576
    local code="${PIPESTATUS[0]}"
    printf '\n[probe exit=%s; 124=timeout, 141 may indicate output truncation]\n' "$code"
}

probe 'Kernel and architecture' uname -srm
probe 'OS release' cat /etc/os-release
probe 'Ubuntu release details' lsb_release -a
probe 'Static hostname (private report)' hostname
probe 'CPU' lscpu
probe 'Memory' cat /proc/meminfo
probe 'Current load (not a benchmark)' cat /proc/loadavg
probe 'SSH account identity/groups' id
probe 'Dedicated photos account, if present' id photos
probe 'Local filesystem capacity only (no directory traversal)' df -lhT
probe 'Mount targets/sources/types (credential-bearing mount options excluded)' findmnt -rn -o TARGET,SOURCE,FSTYPE
probe '/mnt/Media mount and generic VFS flags' findmnt -T /mnt/Media -o TARGET,SOURCE,FSTYPE,VFS-OPTIONS
probe '/mnt/Media selected filesystem flags only' bash --noprofile --norc -c \
    'findmnt -rn -T /mnt/Media -o OPTIONS | tr "," "\n" | awk '\''/^(ro|rw|nosuid|nodev|noexec|relatime|noatime|atime|lazytime|sync|async|dirsync|discard|nodiscard|utf8)$/ || /^(uid|gid|umask|fmask|dmask)=[0-9]+$/ || /^iocharset=[[:alnum:]_.-]+$/ {print}'\'
probe 'Selected directory metadata; no contents listed' bash --noprofile --norc -c \
    'for p in /mnt/Media /var/lib/postgresql /var/lib/photos /var/cache/photos /opt/photos; do if [ -d "$p" ]; then stat -c "%n | mode=%a uid=%u gid=%g device=%d inode=%i" "$p"; if [ -r "$p" ]; then echo "  SSH account: readable"; fi; if [ -w "$p" ]; then echo "  SSH account: writable (not tested with a write)"; fi; else printf "%s: absent or inaccessible\n" "$p"; fi; done'
probe 'Running service unit names/states only' bash --noprofile --norc -c \
    'systemctl list-units --type=service --state=running --no-legend --no-pager --plain | awk "{print \$1,\$3,\$4}"'
probe 'Failed service unit names/states only' bash --noprofile --norc -c \
    'systemctl list-units --type=service --state=failed --no-legend --no-pager --plain | awk "{print \$1,\$3,\$4}"'
probe 'Service resource limits/status; no environment or command lines' systemctl show \
    photos.service nginx.service postgresql.service docker.service navidrome.service \
    -p Id -p LoadState -p ActiveState -p SubState -p MemoryCurrent -p MemoryPeak -p MemoryHigh -p MemoryMax -p CPUQuotaPerSecUSec --no-pager
probe 'Process names and current resource usage; NEVER argv/environment' ps -eo pid,user,comm,pcpu,pmem,rss --sort=-rss
probe 'Listening TCP/UDP sockets; no process command lines' ss -lntu
probe 'Interface addresses (private report)' ip -brief address
probe 'IPv4 routes (private report)' ip -4 route show
probe 'IPv6 routes (private report)' ip -6 route show
probe 'Ubuntu UFW status; may require privileged account, no sudo attempted' ufw status verbose
probe 'systemd version' systemctl --version
probe 'nginx version only; NEVER nginx -T' nginx -v
probe 'Default FFmpeg version/build license flags' ffmpeg -version
probe 'FFmpeg build configuration' ffmpeg -buildconf
probe 'Selected available decoders; no media opened' bash --noprofile --norc -c \
    'ffmpeg -hide_banner -decoders 2>/dev/null | awk "/heic|heif|hevc|h264|av1|mjpeg|aac/ {print}"'
probe 'ffprobe version' ffprobe -version
if [ -x /usr/local/bin/ffmpeg ] && [ /usr/local/bin/ffmpeg != "$(command -v ffmpeg)" ]; then
    probe 'Additional /usr/local FFmpeg build' /usr/local/bin/ffmpeg -version
fi
probe 'Python version (no package/environment dump)' python3 --version
probe 'PostgreSQL client version; no connection/SQL' psql --version
probe 'PostgreSQL dump client version' pg_dump --version
probe 'Default PostgreSQL build version' pg_config --version
probe 'Loopback PostgreSQL readiness only; no credentials requested' pg_isready -h 127.0.0.1 -p 5432 -t 2
probe 'Available pgvector control metadata; NOT proof it is enabled in a database' bash --noprofile --norc -c \
    'for p in /usr/share/postgresql/*/extension/vector.control /usr/local/share/postgresql/extension/vector.control; do if [ -f "$p" ]; then printf "%s\n" "$p"; sed -n "/^default_version/p;/^module_pathname/p" "$p"; fi; done'
if command -v dpkg-query >/dev/null 2>&1; then
    probe 'Relevant Debian package versions only' dpkg-query -W \
        '-f=${binary:Package}\t${Version}\n' 'postgresql*' '*pgvector*' 'ffmpeg' 'nginx*' 'bubblewrap' 'python3*' 'libheif*' 'apparmor' 'apparmor-utils' 'ufw' 'systemd' 'rustc' 'cargo'
elif command -v rpm >/dev/null 2>&1; then
    probe 'Relevant RPM package versions only' rpm -q --qf '%{NAME}\t%{VERSION}-%{RELEASE}\n' \
        postgresql postgresql-server pgvector ffmpeg nginx bubblewrap python3 libheif
elif command -v apk >/dev/null 2>&1; then
    probe 'Relevant Alpine package versions only' apk info -v postgresql pgvector ffmpeg nginx bubblewrap python3 libheif
fi
probe 'Installed Rust toolchain versions (direct binaries, no rustup downloads)' bash --noprofile --norc -c \
    'count=0; for p in "$HOME"/.rustup/toolchains/*/bin/rustc; do if [ -x "$p" ]; then "$p" --version; count=$((count+1)); if [ "$count" -ge 8 ]; then break; fi; fi; done; if [ "$count" -eq 0 ]; then echo "No toolchains found in the default user rustup directory; other installations are not ruled out."; fi'
probe 'Bubblewrap version; no sandbox launched' bwrap --version
probe 'Namespace kernel settings; settings do NOT prove usable isolation' bash --noprofile --norc -c \
    'for p in /proc/sys/kernel/unprivileged_userns_clone /proc/sys/user/max_user_namespaces /proc/sys/kernel/apparmor_restrict_unprivileged_userns /sys/module/apparmor/parameters/enabled; do if [ -r "$p" ]; then printf "%s: " "$p"; cat "$p"; else printf "%s: absent or unreadable\n" "$p"; fi; done'
probe 'Cgroup filesystem type' stat -fc %T /sys/fs/cgroup
probe 'SELinux enforcement, if installed' getenforce
probe 'Ubuntu AppArmor enabled check; no policy/config dump' aa-status --enabled
if command -v docker >/dev/null 2>&1; then
    probe 'Local Docker socket only: container names/images/status/ports, NEVER inspect/env/commands' \
        env -u DOCKER_CONTEXT -u DOCKER_HOST -u DOCKER_TLS_VERIFY -u DOCKER_CERT_PATH \
        docker --host unix:///var/run/docker.sock ps --format '{{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}'
fi
printf '\n## Checks deliberately NOT performed\n'
printf '%s\n' \
 'No sudo or privileged escalation, package installs, service changes or remote files.' \
 'No photo contents, recursive media scans, collection du, secrets, config files, logs or database SQL.' \
 'No nginx -T, systemctl Environment/ExecStart, process argv, Docker inspect or environment dumps.' \
 'No benchmarks, sandbox activation, mount interruption tests or backup/restore operations.' \
 'Need later: database administrator verifies pgvector in the selected database.' \
 'Need later: actual codec, namespace, workload, HTTPS/VPN and independent-restore acceptance.' \
 'Normal SSH/connection audit logs and filesystem access times may be updated by read-only probes.' \
 'Review this private report before sharing: hostnames, IPs, paths, users and workload names are sensitive.'
printf '\n=== INVENTORY COMPLETE ===\n'
'''


def validate_host(value):
    if not value or value != value.strip() or value.count("@") > 1:
        raise ValueError("Use an SSH alias, hostname or user@hostname (no password/SSH flags)")
    if "@" in value:
        user, host = value.split("@")
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", user):
            raise ValueError("Invalid SSH username; passwords must only be entered at SSH's prompt")
    else:
        host = value
    if ":" in host:
        if host.startswith("[") != host.endswith("]"):
            raise ValueError("Mismatched IPv6 brackets")
        host = host[1:-1] if host.startswith("[") else host
        ipaddress.IPv6Address(host)
        if "%" in host and not re.fullmatch(r"[A-Za-z0-9_.-]+", host.split("%", 1)[1]):
            raise ValueError("Invalid IPv6 scope identifier")
    elif not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", host):
        raise ValueError("Invalid SSH host or alias")
    return (value.split("@", 1)[0] + "@" if "@" in value else "") + host


def ssh_command(host, port=None):
    host = validate_host(host)
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("SSH port must be 1–65535")
    command = ["ssh", "-T", "-o", "StrictHostKeyChecking=ask",
               "-o", "ConnectTimeout=15", "-o", "ConnectionAttempts=1",
               "-o", "ClearAllForwardings=yes", "-o", "ForwardAgent=no",
               "-o", "ForwardX11=no", "-o", "PermitLocalCommand=no",
               "-o", "ControlMaster=no", "-o", "ControlPath=none", "-o", "ControlPersist=no",
               "-o", "RemoteCommand=none"]
    if port is not None:
        command += ["-p", str(port)]
    return command + ["--", host, "env -u BASH_ENV -u ENV bash --noprofile --norc -s"]


def redact(text):
    # Defense in depth. The collector primarily avoids secret-bearing sources.
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    text = "".join(c for c in text if c in "\n\t" or not unicodedata.category(c).startswith("C"))
    text = re.sub(r"(?i)((?:[a-z][a-z0-9+.-]*:)?//)[^/\s@]+@", r"\1[REDACTED]@", text)
    text = re.sub(r"(?im)(\bauthorization\s*[:=]\s*)[^\n]+", r"\1[REDACTED]", text)
    text = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*", "Bearer [REDACTED]", text)
    text = re.sub(r"""(?ix)\b(password|passwd|passphrase|secret|token|authorization|credentials?)
                   (\s*[:=]\s*)("[^"]*"|'[^']*'|[^\s,;]+)""", r"\1\2[REDACTED]", text)
    return text


def report_path(requested=None):
    path = (requested or REPORTS / (
        "inventory-" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        + "-" + secrets.token_hex(3) + ".txt")).resolve()
    if not path.is_relative_to((ROOT / "data").resolve()):
        raise ValueError("Reports must stay inside this project's ignored data/ directory")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.parent.stat().st_mode & 0o077:
        raise ValueError("Report directory must be private; use chmod 700 or choose a new directory")
    return path


def collect(command, output, seconds=300):
    # SSH authenticates using /dev/tty, its agent or normal key configuration.
    # Nothing here handles or records a password; stderr remains on the terminal.
    with open(output, "x", encoding="utf-8", opener=lambda path, flags: os.open(path, flags, 0o600)) as report:
        report.write("Private SSH inventory — review before sharing.\n")
        report.flush()
        process = None
        try:
            process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            stdout, _ = process.communicate(COLLECTOR.encode(), timeout=seconds)
            text = redact(stdout.decode("utf-8", errors="replace"))
            report.write(text)
            complete = process.returncode == 0 and text.rstrip().endswith(COMPLETE)
            report.write("\nLOCAL RESULT: " + ("complete" if complete else "INCOMPLETE — SSH/collector failed") + "\n")
            return 0 if complete else 1
        except subprocess.TimeoutExpired:
            process.kill()
            stdout, _ = process.communicate()
            report.write(redact(stdout.decode("utf-8", errors="replace")))
            report.write("\nLOCAL RESULT: INCOMPLETE — overall timeout\n")
            return 2
        except KeyboardInterrupt:
            if process is not None:
                process.kill()
                stdout, _ = process.communicate()
                report.write(redact(stdout.decode("utf-8", errors="replace")))
            report.write("\nLOCAL RESULT: INCOMPLETE — cancelled\n")
            return 130
        except OSError:
            report.write("\nLOCAL RESULT: INCOMPLETE — could not run SSH\n")
            return 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", nargs="?", help="Existing SSH alias or user@hostname; prompted if omitted")
    parser.add_argument("--port", type=int)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--timeout", type=int, default=300, help="Overall seconds including SSH authentication (default 300)")
    parser.add_argument("--dry-run", action="store_true", help="Show the SSH command without connecting or writing a report")
    parser.add_argument("--print-collector", action="store_true", help="Review the remote script without connecting")
    args = parser.parse_args()
    if args.print_collector:
        print(COLLECTOR)
        return 0
    try:
        host = args.host or input("SSH server (user@hostname or SSH alias): ").strip()
        command = ssh_command(host, args.port)
        if not 15 <= args.timeout <= 1800:
            raise ValueError("Overall timeout must be 15–1800 seconds")
        if args.dry_run:
            print(shlex.join(command))
            print("No connection made; collector would run over SSH stdin, without sudo or remote files.")
            return 0
        output = report_path(args.output)
        print("SSH will handle authentication and host-key verification. Verify unfamiliar fingerprints.")
        print("Collecting bounded read-only metadata; no sudo, installs or photo scans.")
        result = collect(command, output, args.timeout)
        print(f"{'Saved' if result == 0 else 'Saved INCOMPLETE'} private report: {output}")
        print("Keep it private and review before sharing; no raw inventory is printed here.")
        return result
    except (ValueError, OSError, EOFError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    sys.exit(main())
