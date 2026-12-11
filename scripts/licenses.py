#!/usr/bin/env python3
"""Record name/version/license only; never include personal media or local source paths."""
import json
import argparse
import os
from pathlib import Path
import shutil
import subprocess

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--visual-python", help="Optional isolated visual-worker Python executable")
args = parser.parse_args()
cargo = shutil.which("cargo") or str(Path.home() / ".cargo/bin/cargo")
metadata = json.loads(subprocess.check_output([cargo, "metadata", "--format-version", "1"], cwd=root))
rust = sorted([{"name": p["name"], "version": p["version"], "license": p["license"]}
    for p in metadata["packages"] if p["source"]], key=lambda p: (p["name"], p["version"]))
javascript = []
for directory, subdirs, files in os.walk(root / "web/node_modules"):
    subdirs[:] = [d for d in subdirs if not d.startswith(".")]
    if "package.json" in files:
        p = json.loads((Path(directory) / "package.json").read_text())
        if p.get("name") and p.get("version"):
            javascript.append({"name": p["name"], "version": p["version"], "license": p.get("license", "REVIEW")})
out = {"notice": "Inventory, not legal approval. Includes development dependencies. Android/platform notices require separate review.",
    "rust": rust, "javascript": sorted(javascript, key=lambda p: (p["name"], p["version"]))}
if args.visual_python:
    code = """import importlib.metadata,json
rows=[]
for d in importlib.metadata.distributions():
 expression=d.metadata.get('License-Expression')
 declared=d.metadata.get('License') or ''
 rows.append({'name':d.metadata['Name'],'version':d.version,
  'license':expression or (declared if len(declared)<200 else 'See distribution LICENSE (long declaration)'),
  'license_files':d.metadata.get_all('License-File') or []})
print(json.dumps(sorted(rows,key=lambda r:r['name'].lower())))"""
    out["python_visual_environment"] = json.loads(subprocess.check_output([args.visual_python, "-c", code], text=True))
    out["visual_model"] = {"repository": "openai/clip-vit-base-patch32",
        "revision": "3d74acf9a28c67741b2f4f2ea7635f0aaf6f0268",
        "upstream_code_license": "MIT", "checkpoint_license": "REVIEW: no separate license file in pinned HF repository",
        "bundled_weights": False}
(root / "docs/dependencies.json").write_text(json.dumps(out, indent=2) + "\n")
print(f"Recorded {len(rust)} Rust and {len(javascript)} JavaScript package licenses.")
