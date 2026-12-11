#!/usr/bin/env python3
"""Private frame/clock adapter: bounded disk cache and no token-bearing URLs."""
import argparse
import json
import os
from pathlib import Path
import urllib.parse
import urllib.request

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--server", required=True)
    parser.add_argument("--album")
    parser.add_argument("--cache", type=Path, default=Path("data/slideshow"))
    parser.add_argument("--count", type=int, default=20)
    args = parser.parse_args()
    parsed = urllib.parse.urlsplit(args.server)
    if parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1"}):
        parser.error("Use HTTPS, except for a loopback-only demo")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        parser.error("Use a plain server origin")
    token = os.environ.get("PHOTOS_API_TOKEN")
    if not token:
        parser.error("Set PHOTOS_API_TOKEN to an album-restricted read-only token")
    args.cache.mkdir(parents=True, exist_ok=True)
    index = args.cache / "index.json"
    old = json.loads(index.read_text()) if index.exists() else []
    def fetch(path):
        request = urllib.request.Request(args.server.rstrip("/") + "/api/v1" + path,
            headers={"Authorization": f"Bearer {token}"})
        return urllib.request.urlopen(request, timeout=20)
    query = {"limit": str(max(1, min(args.count, 100))), "media_type": "photo,live"}
    if args.album:
        query["album_id"] = args.album
    try:
        with fetch("/assets/random?" + urllib.parse.urlencode(query)) as response:
            assets = json.load(response)["items"]
        new = []
        for asset in assets:
            name = f'{asset["id"]}-{asset["version"]}.jpg'
            destination = args.cache / name
            if not destination.exists():
                with fetch(f'/assets/{asset["id"]}/preview') as response:
                    # Display renditions are bounded server-side; limit the adapter too.
                    data = response.read(16 * 1024 * 1024 + 1)
                    if len(data) > 16 * 1024 * 1024:
                        raise ValueError("Preview exceeds cache item limit")
                partial = destination.with_suffix(".partial")
                partial.write_bytes(data)
                partial.replace(destination)
            new.append({"id": asset["id"], "file": name, "name": asset["name"]})
        # Keep offline fallback if a batch has no eligible photos.
        if new:
            temporary = index.with_suffix(".partial")
            temporary.write_text(json.dumps(new))
            temporary.replace(index)
            keep = {item["file"] for item in new}
            for file in args.cache.glob("*.jpg"):
                if file.name not in keep:
                    file.unlink()
            old = new
    except (OSError, ValueError) as error:
        print(f"Server unavailable or batch failed; retaining cached photos: {error}")
    print(json.dumps(old, indent=2))

if __name__ == "__main__":
    main()
