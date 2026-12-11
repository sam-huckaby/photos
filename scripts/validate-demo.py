#!/usr/bin/env python3
"""Read/check local demo originals, measure catalog requests, and test the clock adapter."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]

def digest(path):
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.digest()

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8088)
    parser.add_argument("--pid", type=int)
    args = parser.parse_args()
    base = f"http://127.0.0.1:{args.port}"
    credential = None
    integration = None
    def api(path, data=None, method=None, token=None):
        headers = {"Content-Type": "application/json"}
        if token or credential:
            headers["Authorization"] = "Bearer " + (token or credential)
        request = urllib.request.Request(base + "/api/v1" + path, headers=headers,
            data=json.dumps(data).encode() if data is not None else None, method=method)
        with urllib.request.urlopen(request, timeout=15) as response:
            body = response.read()
            return json.loads(body) if body else None
    account = json.loads((ROOT / "data/demo-access.json").read_text())
    credential = api("/auth/login", account)["token"]
    try:
        library = api("/libraries")[0]["id"]
        deadline = time.monotonic() + 120
        while True:
            status = api("/status")
            if not any(job["status"] in {"pending", "running"} for job in status["jobs"]):
                break
            if time.monotonic() >= deadline:
                raise RuntimeError("Demo preview queue did not drain within two minutes")
            time.sleep(0.25)
        assert not any(job["status"] == "failed" for job in status["jobs"]), "Preview jobs failed"
        verified = 0
        for file in (ROOT / "demo-media").rglob("*"):
            if not file.is_file():
                continue
            relative = file.relative_to(ROOT / "demo-media")
            source = (Path.home() / "echo-show-dev/Clock/app/src/main/res/drawable-nodpi" / file.name
                if relative.parts[0] == "portal-clock"
                else Path.home() / "Downloads" / Path(*relative.parts[1:]))
            assert digest(file) == digest(source), f"Fixture differs from source: {file.name}"
            verified += 1
        latencies = []
        for _ in range(25):
            start = time.perf_counter()
            page = api(f"/assets?library_id={library}&limit=60")
            latencies.append((time.perf_counter() - start) * 1000)
        assert len(page["items"]) == verified, "Demo has missing/extra/trashed assets"
        assert all(asset["width"] and asset["height"] for asset in page["items"])
        assert not status["independent_backup_verified"]
        integration = api("/tokens", {"name": "Temporary adapter validation", "library_id": library})
        environment = os.environ | {"PHOTOS_API_TOKEN": integration["token"]}
        cache = ROOT / "data/slideshow-validation"
        command = ["python3", str(ROOT / "integrations/slideshow/slideshow.py"),
            "--server", base, "--cache", str(cache), "--count", "5"]
        result = subprocess.run(command, env=environment, check=True, capture_output=True, text=True)
        cached = json.loads(result.stdout)
        assert len(cached) == 5
        before = {file.name: digest(file) for file in cache.glob("*.jpg")}
        offline = command.copy(); offline[offline.index(base)] = "http://127.0.0.1:1"
        subprocess.run(offline, env=environment, check=True, capture_output=True, text=True)
        assert before == {file.name: digest(file) for file in cache.glob("*.jpg")}
        summary = {
            "active_demo_assets": len(page["items"]), "source_copies_sha256_verified": verified,
            "preview_jobs_done": sum(job["status"] == "done" for job in status["jobs"]),
            "preview_jobs_failed": sum(job["status"] == "failed" for job in status["jobs"]),
            "cache_bytes": status["cache_used_bytes"], "clock_adapter_cached_images": len(cached),
            "clock_adapter_offline_fallback_verified": True,
            "catalog_requests": len(latencies), "catalog_median_ms": round(statistics.median(latencies), 2),
            "catalog_p95_ms": round(sorted(latencies)[23], 2),
            "note": "Local macOS debug build with 37 demo assets; not a production home-server or peak-codec benchmark."
        }
        if args.pid:
            summary["api_parent_rss_mib"] = round(int(subprocess.check_output(["ps", "-o", "rss=", "-p", str(args.pid)]).strip()) / 1024, 1)
        (ROOT / "data/validation-summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        print(json.dumps(summary, indent=2))
    finally:
        if integration:
            api("/tokens/" + integration["id"], method="DELETE")
        if credential:
            api("/auth/logout", method="POST")

if __name__ == "__main__":
    main()
