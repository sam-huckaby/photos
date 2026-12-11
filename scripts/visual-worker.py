#!/usr/bin/env python3
"""Offline CLIP CPU inference subprocess. Only bounded previews/text cross stdin.

No database/network credentials are needed. Stdout is exclusively JSONL.
The Rust parent serializes requests, bounds output and kills stalled workers.
"""
import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import sys
import threading
import time

MODEL_KEY = "openai-clip-b32-3d74acf9-clip224-v1"
REVISION = "3d74acf9a28c67741b2f4f2ea7635f0aaf6f0268"
FILES = {"README.md", "config.json", "merges.txt", "preprocessor_config.json",
         "pytorch_model.bin", "special_tokens_map.json", "tokenizer.json",
         "tokenizer_config.json", "vocab.json"}


def verify_model(directory):
    manifest = json.loads((directory / "visual-model.json").read_text())
    if manifest["model_key"] != MODEL_KEY or manifest["revision"] != REVISION:
        raise ValueError("Unsupported model/pipeline revision")
    if len(manifest["files"]) != len(FILES) or {item["name"] for item in manifest["files"]} != FILES:
        raise ValueError("Incomplete model inventory")
    for item in manifest["files"]:
        path = directory / item["name"]
        if not path.is_file() or path.is_symlink():
            raise ValueError("Missing/unsafe model file")
        with path.open("rb") as stream:
            checksum = hashlib.file_digest(stream, "sha256").hexdigest()
        if path.stat().st_size != item["bytes"] or checksum != item["sha256"]:
            raise ValueError("Model checksum mismatch")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--max-rss-mib", type=int, default=2048)
    args = parser.parse_args()
    if not 1 <= args.threads <= 4 or not 512 <= args.max_rss_mib <= 8192:
        parser.error("Invalid worker resource budget")
    for package, version in {"torch": "2.9.1", "transformers": "4.57.6", "Pillow": "12.1.0",
                             "tokenizers": "0.22.2", "regex": "2026.12.10"}.items():
        if importlib.metadata.version(package).split("+", 1)[0] != version:
            parser.error("Use the pinned visual-worker runtime requirements")
    import psutil
    process = psutil.Process()

    def watchdog():
        while True:
            if process.memory_info().rss > args.max_rss_mib * 1024**2:
                os._exit(75)
            time.sleep(.1)
    threading.Thread(target=watchdog, daemon=True).start()
    try:
        os.nice(10)
    except OSError:
        pass
    for key in ["HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_HUB_DISABLE_TELEMETRY", "DO_NOT_TRACK"]:
        os.environ[key] = "1"
    os.environ["TOKENIZERS_PARALLELISM"] = "false"
    for key in ["OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"]:
        os.environ[key] = str(args.threads)
    verify_model(args.model)
    import torch
    from PIL import Image, ImageOps
    from transformers import AutoModel, AutoProcessor
    Image.MAX_IMAGE_PIXELS = 1600 * 1600
    torch.set_num_threads(args.threads)
    torch.set_num_interop_threads(1)
    processor = AutoProcessor.from_pretrained(args.model, local_files_only=True,
                                             trust_remote_code=False, use_fast=False)
    model = AutoModel.from_pretrained(args.model, local_files_only=True,
                                     trust_remote_code=False, use_safetensors=False,
                                     weights_only=True, torch_dtype=torch.float32,
                                     attn_implementation="eager").to("cpu").eval()
    for line in sys.stdin:
        if len(line) > 16384:
            raise ValueError("Request too large")
        try:
            request = json.loads(line)
            with torch.inference_mode():
                if request["kind"] == "image":
                    path = Path(request["path"])
                    if path.stat().st_size > 16 * 1024**2:
                        raise ValueError("Preview exceeds size limit")
                    with Image.open(path) as image:
                        if max(image.size) > 1600 or image.format != "JPEG":
                            raise ValueError("Expected a bounded JPEG preview")
                        inputs = processor(images=ImageOps.exif_transpose(image).convert("RGB"), return_tensors="pt")
                    features = model.get_image_features(**inputs)
                elif request["kind"] == "text":
                    text = request["text"].strip()
                    if not text or len(text.encode("utf-8")) > 1000:
                        raise ValueError("Invalid query length")
                    inputs = processor(text=["a photo of " + text], padding="max_length",
                                       max_length=77, truncation=True, return_tensors="pt")
                    features = model.get_text_features(**inputs)
                else:
                    raise ValueError("Unknown request kind")
                vector = torch.nn.functional.normalize(features.float(), dim=-1).flatten().tolist()
            print(json.dumps({"model_key": MODEL_KEY, "embedding": vector}, allow_nan=False), flush=True)
        except Exception:
            # Do not echo private paths, user queries, or parser exception contents.
            print(json.dumps({"error": "Visual inference failed; verify preview/model and retry"}), flush=True)


if __name__ == "__main__":
    main()
