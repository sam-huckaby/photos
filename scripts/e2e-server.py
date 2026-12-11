#!/usr/bin/env python3
"""Disposable E2E server. Never mutates the interactive demo database."""
import json
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import tempfile
import time
import urllib.request
from postgres import ensure,connection_environment
import os
import shutil

ROOT = Path(__file__).resolve().parents[1]

def main():
    os.environ.update(ensure())
    os.environ["PHOTOS_DATABASE_SCHEMA"]="e2e_"+secrets.token_hex(12)
    runs = ROOT / "data/e2e-runs"
    runs.mkdir(parents=True, exist_ok=True)
    child = None
    def stop(*_):
        if child is not None and child.poll() is None:
            child.send_signal(signal.SIGINT)
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)
    with tempfile.TemporaryDirectory(prefix="run-", dir=runs) as directory:
        work = Path(directory)
        external=work/"external"
        (external/"nested/deeper").mkdir(parents=True)
        fixtures=sorted((ROOT/"demo-media").rglob("*.jpg"))[:2]
        if len(fixtures)!=2:
            raise RuntimeError("Two private JPEG fixtures are required")
        shutil.copyfile(fixtures[0],external/"one.jpg")
        shutil.copyfile(fixtures[1],external/"nested/deeper/two.jpg")
        (external/"notes.txt").write_text("Source sidecar stays untouched.")
        os.environ["PHOTOS_INGEST_ROOTS"]=str(external.resolve())
        common = [str(ROOT / "target/debug/photos"), "--data", str(work / "state"),
            "--originals", str(work / "originals"), "--cache", str(work / "cache"),
            "--reserve-bytes", "1073741824"]
        bootstrap = secrets.token_urlsafe(32)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]
        def request(path, data=None, token=None):
            headers = {"Content-Type": "application/json"}
            if token:
                headers["Authorization"] = "Bearer " + token
            req = urllib.request.Request(f"http://127.0.0.1:{port}/api/v1{path}",
                headers=headers, data=json.dumps(data).encode() if data is not None else None)
            with urllib.request.urlopen(req, timeout=10) as response:
                return json.load(response)
        child = subprocess.Popen(common + ["serve", "--bind", f"127.0.0.1:{port}"], cwd=ROOT,
            env=os.environ | {"PHOTOS_BOOTSTRAP_TOKEN": bootstrap}, stdout=subprocess.DEVNULL)
        try:
            for _ in range(100):
                if child.poll() is not None:
                    raise RuntimeError("E2E bootstrap server exited")
                try:
                    request("/health"); break
                except OSError:
                    time.sleep(0.1)
            else:
                raise RuntimeError("E2E bootstrap timeout")
            token = request("/auth/bootstrap", {"email": "e2e@photos.local",
                "password": "local-only-e2e-password", "name": "Demo", "bootstrap_token": bootstrap})["token"]
            library = request("/libraries", token=token)[0]["id"]
        finally:
            child.send_signal(signal.SIGINT); child.wait(timeout=10); child = None
        result = subprocess.run(common + ["import", "inspect", str(ROOT / "demo-media")],
            cwd=ROOT, check=True, capture_output=True, text=True)
        inventory = json.loads(result.stdout)
        subprocess.run(common + ["import", "adopt", inventory["id"], "--library", library],
            cwd=ROOT, check=True, stdout=subprocess.DEVNULL)
        child = subprocess.Popen(common + ["serve", "--bind", "127.0.0.1:8089", "--web", str(ROOT / "web/dist")], cwd=ROOT)
        try:
            child.wait()
        except KeyboardInterrupt:
            pass
        finally:
            if child.poll() is None:
                child.send_signal(signal.SIGINT)
                child.wait(timeout=10)
            child = None
            subprocess.run([str(Path(os.environ["PHOTOS_PG_BIN"])/"psql"),"-X","-c",
                f'DROP SCHEMA "{os.environ["PHOTOS_DATABASE_SCHEMA"]}" CASCADE'],
                env=os.environ|connection_environment(os.environ["PHOTOS_DATABASE_URL"]),
                stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,check=True)

if __name__ == "__main__":
    main()
