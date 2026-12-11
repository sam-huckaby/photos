#!/usr/bin/env python3
"""Measure the actual offline worker on private copied demo previews, not originals."""
import argparse
import hashlib
import json
from pathlib import Path
import select
import statistics
import subprocess
import sys
import threading
import time


def main():
    import psutil
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=root / "data/semantic-benchmark/run-2")
    parser.add_argument("--model", type=Path, default=root / "data/visual-model")
    parser.add_argument("--output", type=Path, default=root / "data/visual-worker-benchmark.json")
    args = parser.parse_args()
    if not args.output.resolve().is_relative_to((root / "data").resolve()):
        parser.error("Private measurements must stay inside ignored data/")
    if args.output.exists():
        parser.error("Refusing to overwrite previous measurements")
    dataset = json.loads((args.dataset / "dataset.json").read_text())
    for item in dataset:
        with (args.dataset / item["image"]).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != item["preview_sha256"]:
                parser.error("Copied preview checksum mismatch")
    began = time.perf_counter()
    child = subprocess.Popen([sys.executable, "-u", str(root / "scripts/visual-worker.py"),
                              "--model", str(args.model), "--threads", "2", "--max-rss-mib", "2048"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    stop = threading.Event()
    peak = [0]

    def monitor():
        process = psutil.Process(child.pid)
        while not stop.wait(.01):
            try:
                peak[0] = max(peak[0], process.memory_info().rss)
            except psutil.NoSuchProcess:
                return
    thread = threading.Thread(target=monitor, daemon=True)
    thread.start()

    def request(value):
        child.stdin.write((json.dumps(value) + "\n").encode())
        child.stdin.flush()
        if not select.select([child.stdout], [], [], 60)[0]:
            raise RuntimeError("Worker timed out")
        response = json.loads(child.stdout.readline(65536))
        if response.get("model_key") != "openai-clip-b32-3d74acf9-clip224-v1" or len(response.get("embedding", [])) != 512:
            raise RuntimeError("Worker inference failed")
        return response["embedding"]
    try:
        request({"kind": "text", "text": "a horse"})
        first_ready = time.perf_counter() - began
        for item in dataset[:3]:
            request({"kind": "image", "path": str(args.dataset / item["image"])})
        times, embeddings = [], []
        for item in dataset:
            start = time.perf_counter()
            embeddings.append(request({"kind": "image", "path": str(args.dataset / item["image"])}))
            times.append(time.perf_counter() - start)
        query_times, rankings = [], {}
        queries = ["a beach", "snow", "a water bottle", "people in a car", "red rock cliffs", "a Christmas tree", "a horse"]
        for _ in range(3):
            for query in queries:
                start = time.perf_counter()
                text = request({"kind": "text", "text": query})
                query_times.append(time.perf_counter() - start)
                scores = [sum(x*y for x, y in zip(text, vector)) for vector in embeddings]
                rankings[query] = sorted(range(len(dataset)), key=lambda i: scores[i], reverse=True)[:5]
        result = {"runtime": "actual scripts/visual-worker.py, CPU float32, two threads, batch one",
                  "images": len(dataset), "startup_through_first_query_seconds": first_ready,
                  "peak_rss_bytes": peak[0], "images_per_second": len(dataset) / sum(times),
                  "image_ms_p50": statistics.median(times)*1000,
                  "text_ms_p50": statistics.median(query_times)*1000,
                  "private_top5_indices": rankings,
                  "limitations": "One local run; includes JSON IPC and worker preprocessing, not PostgreSQL, preview generation or HTTP."}
        args.output.write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result, indent=2))
    finally:
        stop.set()
        child.kill()
        child.wait()
        thread.join()
    for item in dataset:
        with (args.dataset / item["image"]).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != item["preview_sha256"]:
                raise RuntimeError("Preview changed")


if __name__ == "__main__":
    main()
