#!/usr/bin/env python3
"""Build, initialize, and import local private fixtures. Never adopts/moves source files."""
import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import subprocess
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
CARGO = shutil.which("cargo") or str(Path.home() / ".cargo/bin/cargo")

def run(*args):
    return subprocess.run(args, cwd=ROOT, check=True, text=True, capture_output=True)

def api(port, path, data=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(f"http://127.0.0.1:{port}/api/v1{path}",
        data=json.dumps(data).encode() if data is not None else None, headers=headers)
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--serve", action="store_true", help="Serve the seeded demo on loopback")
    parser.add_argument("--port", type=int, default=8088)
    args = parser.parse_args()
    os.chdir(ROOT)
    subprocess.run([CARGO, "build"], check=True)
    subprocess.run(["npm", "ci", "--prefix", "web"], check=True)
    subprocess.run(["npm", "run", "build", "--prefix", "web"], check=True)
    state = ROOT / "data"
    state.mkdir(exist_ok=True)
    access = state / "demo-access.json"
    if access.exists():
        account = json.loads(access.read_text())
    else:
        account = {"email": "demo@photos.local", "password": secrets.token_urlsafe(20)}
        fd = os.open(access, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump(account, stream)
    secret = secrets.token_urlsafe(32)
    env = os.environ | {"PHOTOS_BOOTSTRAP_TOKEN": secret}
    binary = ROOT / "target/debug/photos"
    common = [str(binary), "--reserve-bytes", "1073741824"]
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    log = (state / "demo-setup.log").open("a")
    process = subprocess.Popen(common + ["serve", "--bind", f"127.0.0.1:{port}"], cwd=ROOT, env=env, stdout=log, stderr=log)
    try:
        for _ in range(100):
            if process.poll() is not None:
                raise RuntimeError("Demo setup server exited; see data/demo-setup.log")
            try:
                health = api(port, "/health")
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError("Demo setup server did not become ready")
        if not health["initialized"]:
            api(port, "/auth/bootstrap", account | {"name": "Demo", "bootstrap_token": secret})
        token = api(port, "/auth/login", account)["token"]
        library = api(port, "/libraries", token=token)[0]["id"]
    finally:
        process.send_signal(signal.SIGINT)
        process.wait(timeout=10)
        log.close()
    marker = state / "demo-import.json"
    if marker.exists():
        inventory = json.loads(marker.read_text())
    else:
        inventory = json.loads(run(*common, "import", "inspect", str(ROOT / "demo-media")).stdout)
        marker.write_text(json.dumps(inventory))
    import_id = inventory["id"]
    subprocess.run(common + ["import", "adopt", import_id, "--library", library, "--retry"], check=True)
    subprocess.run(common + ["import", "verify", import_id], check=True)
    print(f"\nDemo initialized. Credentials: {access} (local-only, mode 0600)")
    print(f"Run: {binary} --reserve-bytes 1073741824 serve --bind 127.0.0.1:{args.port}")
    if args.serve:
        os.execv(str(binary), common + ["serve", "--bind", f"127.0.0.1:{args.port}"])

if __name__ == "__main__":
    main()
