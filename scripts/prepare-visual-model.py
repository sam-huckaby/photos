#!/usr/bin/env python3
"""Explicitly copy the verified local CLIP benchmark artifact for offline use."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("visual_worker", ROOT / "scripts/visual-worker.py")
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--source", type=Path, default=ROOT / "data/semantic-benchmark/models/clip" / worker.REVISION)
parser.add_argument("--destination", type=Path, default=ROOT / "data/visual-model")
args = parser.parse_args()
source, destination = args.source.resolve(), args.destination.resolve()
if not destination.is_relative_to((ROOT / "data").resolve()):
    parser.error("Local model destination must be inside ignored data/")
inventory = json.loads((source / "benchmark-model.json").read_text())
if inventory["revision"] != worker.REVISION or inventory["repo"] != "openai/clip-vit-base-patch32":
    parser.error("Expected the pinned official OpenAI CLIP checkpoint")
if {item["name"] for item in inventory["files"]} != worker.FILES:
    parser.error("Incomplete model inventory")
if destination.exists():
    parser.error("Refusing to overwrite an existing artifact")
if shutil.disk_usage(destination.parent).free < sum(item["bytes"] for item in inventory["files"]) + 1024**3:
    parser.error("Would violate the 1 GiB disk reserve")
for item in inventory["files"]:
    with (source / item["name"]).open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != item["sha256"]:
            parser.error("Source checksum mismatch")
destination.mkdir(mode=0o700)
for item in inventory["files"]:
    shutil.copyfile(source / item["name"], destination / item["name"])
(destination / "visual-model.json").write_text(json.dumps({
    "model_key": worker.MODEL_KEY, "revision": worker.REVISION, "files": inventory["files"],
}, indent=2) + "\n")
worker.verify_model(destination)
print(f"Verified offline model artifact: {destination}")
