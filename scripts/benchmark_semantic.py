#!/usr/bin/env python3
"""Private, reproducible CPU reference benchmark. Does not enable semantic search.

Downloads are explicit. Inference runs offline in separate, monitored processes.
Outputs, checkpoints, images, and rankings belong under ignored data/, never Git.
"""
import argparse
import hashlib
import html
import importlib.metadata
import json
import math
import os
from pathlib import Path
import platform
import resource
import shutil
import socket
import statistics
import subprocess
import sys
import time
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "data/semantic-benchmark"
MODELS = {
    "clip": {"repo": "openai/clip-vit-base-patch32", "revision": "3d74acf9a28c67741b2f4f2ea7635f0aaf6f0268", "weights": "pytorch_model.bin", "license": "MIT", "text_length": 77},
    "siglip": {"repo": "google/siglip-base-patch16-224", "revision": "7fd15f0689c79d79e38b1c2e2e2370a7bf2761ed", "weights": "model.safetensors", "license": "Apache-2.0", "text_length": 64},
    "siglip2": {"repo": "google/siglip2-base-patch16-224", "revision": "75de2d55ec2d0b4efc50b3e9ad70dba96a7b2fa2", "weights": "model.safetensors", "license": "Apache-2.0", "text_length": 64},
}
QUERIES = ["a horse", "a dog", "a cat", "a beach", "a sunset", "a water bottle", "people", "a car", "a forest", "snow",
           "people in a car", "a restaurant", "a kitchen", "red rock cliffs", "a Christmas tree", "bare feet in snow", "an orchard"]


def sha256(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".partial")
    temporary.write_text(json.dumps(value, indent=2) + "\n")
    temporary.replace(path)


def model_dir(key):
    return BASE / "models" / key / MODELS[key]["revision"]


def verify_dataset(work):
    manifest = json.loads((work / "dataset.json").read_text())
    for item in manifest:
        for filename, expected in [(item["original"], item["original_sha256"]),
                                   (item["fixture"], item["original_sha256"]),
                                   (item["preview"], item["preview_sha256"]),
                                   (str(work / item["image"]), item["preview_sha256"])]:
            if sha256(filename) != expected:
                raise RuntimeError(f"Byte integrity mismatch: {filename}")
    return manifest


def prepare(work):
    """Read-only query of the local prototype; copy only already-rendered demo previews."""
    from PIL import Image, ImageDraw
    if (work / "dataset.json").exists():
        print(f"Existing dataset verified: {len(verify_dataset(work))} photos")
        return
    connection = json.loads((ROOT / "data/postgres/connection.json").read_text())
    binary = Path(os.environ.get("PHOTOS_PG_BIN", "/opt/homebrew/opt/postgresql@18/bin")) / "psql"
    environment = os.environ | {
        "PGHOST": "127.0.0.1", "PGPORT": str(connection["port"]), "PGUSER": connection["user"],
        "PGPASSWORD": connection["password"], "PGDATABASE": "postgres",
        "PGOPTIONS": "-c default_transaction_read_only=on",
    }
    # Fully qualify every table; no migrations, logins, extension setup, or catalog writes.
    query = """SELECT COALESCE(json_agg(t ORDER BY t.id),'[]') FROM (
        SELECT a.id,a.name,r.sha256,r.path AS original,r.source_path AS fixture,p.path AS preview
        FROM prototype.assets a
        JOIN prototype.resources r ON r.asset_id=a.id AND r.version=a.current_version AND r.role='still' AND r.status='verified'
        JOIN prototype.previews p ON p.asset_id=a.id AND p.version=a.current_version AND p.kind='preview'
        WHERE a.media_type='photo'
    ) t"""
    rows = json.loads(subprocess.check_output([str(binary), "-X", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-c", query], env=environment, text=True))
    images = work / "images"
    images.mkdir(parents=True, exist_ok=True)
    manifest = []
    for row in rows:
        if not row["fixture"] or not Path(row["fixture"]).resolve().is_relative_to((ROOT / "demo-media").resolve()):
            continue
        if not Path(row["preview"]).resolve().is_relative_to((ROOT / "data/prototype/cache").resolve()):
            raise RuntimeError("Unexpected preview outside the prototype cache")
        if sha256(row["original"]) != row["sha256"] or sha256(row["fixture"]) != row["sha256"]:
            raise RuntimeError("Original/fixture integrity verification failed")
        target = images / f"{len(manifest):02}.jpg"
        shutil.copyfile(row["preview"], target)
        with Image.open(target) as image:
            if max(image.size) > 1600:
                raise RuntimeError("Expected a bounded preview, not a full original")
        manifest.append({"index": len(manifest), "id": row["id"], "name": row["name"],
                         "original": row["original"], "fixture": row["fixture"], "preview": row["preview"],
                         "image": str(target.relative_to(work)), "original_sha256": row["sha256"],
                         "preview_sha256": sha256(target)})
    if len(manifest) != 32:
        raise RuntimeError(f"Expected the 32 private demo photos; found {len(manifest)}. No live assets were altered.")
    write_json(work / "dataset.json", manifest)
    sheet = Image.new("RGB", (6 * 200, math.ceil(len(manifest) / 6) * 180), "white")
    draw = ImageDraw.Draw(sheet)
    for item in manifest:
        with Image.open(work / item["image"]) as image:
            image = image.convert("RGB")
            image.thumbnail((194, 150))
            x, y = item["index"] % 6 * 200, item["index"] // 6 * 180
            sheet.paste(image, (x + (194-image.width)//2, y))
            draw.text((x+4, y+153), f'{item["index"]:02} {item["name"][:23]}', fill="black")
    sheet.save(work / "contact-sheet.jpg", quality=90)
    verify_dataset(work)
    print(f"Prepared {len(manifest)} photo previews; excluded all video posters. Originals unchanged.")


def curl_args(url, dns_fallback=False):
    args = ["curl", "--fail", "--location", "--silent", "--show-error", "--connect-timeout", "20", "--retry", "2"]
    host = urllib.parse.urlsplit(url).hostname
    if dns_fallback and host == "huggingface.co":
        try:
            socket.getaddrinfo(host, 443)
        except socket.gaierror:
            endpoint = "https://dns.google/resolve?" + urllib.parse.urlencode({"name": host, "type": "A"})
            with urllib.request.urlopen(endpoint, timeout=20) as response:
                answer = json.load(response)
            addresses = [row["data"] for row in answer.get("Answer", []) if row["type"] == 1]
            if not addresses:
                raise RuntimeError("No DNS address for official Hugging Face endpoint")
            # Only this request; certificates/hostname verification remain enabled.
            args += ["--resolve", f"{host}:443:{addresses[0]}"]
    return args


def download(key, dns_fallback):
    entry = MODELS[key]
    directory = model_dir(key)
    directory.mkdir(parents=True, exist_ok=True)
    url = f'https://huggingface.co/api/models/{entry["repo"]}/tree/{entry["revision"]}?recursive=true'
    tree = json.loads(subprocess.check_output(curl_args(url, dns_fallback) + ["--max-time", "60", url]))
    files = [row for row in tree if row["type"] == "file" and (
        row["path"] == entry["weights"] or row["path"].endswith((".json", ".txt", ".model")) or row["path"] in ["README.md", "LICENSE"]
    ) and "/" not in row["path"]]
    if not any(row["path"] == entry["weights"] for row in files):
        raise RuntimeError("Pinned checkpoint lacks the expected weights")
    needed = sum(row["size"] for row in files)
    if shutil.disk_usage(directory).free < needed + 1024**3:
        raise RuntimeError("Download would violate the 1 GiB benchmark disk reserve")
    started = time.perf_counter()
    for row in files:
        target = directory / row["path"]
        expected = row.get("lfs", {}).get("oid")
        if target.exists() and target.stat().st_size == row["size"] and (not expected or sha256(target) == expected):
            continue
        source = f'https://huggingface.co/{entry["repo"]}/resolve/{entry["revision"]}/{row["path"]}'
        partial = target.with_suffix(target.suffix + ".partial")
        print(f"Downloading {key}/{row['path']} ({row['size']/1024**2:.1f} MiB)", flush=True)
        subprocess.run(curl_args(source, dns_fallback) + ["--max-time", "1800", "--continue-at", "-", "--output", str(partial), source], check=True)
        if partial.stat().st_size != row["size"] or (expected and sha256(partial) != expected):
            raise RuntimeError("Downloaded checkpoint size/SHA-256 differs from the pinned repository")
        partial.replace(target)
    write_json(directory / "benchmark-model.json", {
        **entry, "download_seconds": time.perf_counter()-started,
        "files": [{"name": row["path"], "bytes": (directory/row["path"]).stat().st_size,
                   "sha256": sha256(directory/row["path"])} for row in files],
    })
    print(f"{key}: checkpoint verified; {needed/1024**2:.1f} MiB selected files", flush=True)


def percentile(values, q):
    ordered = sorted(values)
    position = (len(ordered)-1)*q
    lo, hi = math.floor(position), math.ceil(position)
    return ordered[lo] + (ordered[hi]-ordered[lo])*(position-lo)


def worker(work, key, repetition, threads):
    started = time.perf_counter()
    import torch
    import numpy as np
    import psutil
    from PIL import Image
    from transformers import AutoModel, AutoProcessor
    imported = time.perf_counter()
    torch.set_num_threads(threads)
    torch.set_num_interop_threads(1)
    torch.manual_seed(0)
    entry = MODELS[key]
    directory = model_dir(key)
    inventory = json.loads((directory / "benchmark-model.json").read_text())
    for file in inventory["files"]:
        if sha256(directory / file["name"]) != file["sha256"]:
            raise RuntimeError("Model changed after download")
    model_started = time.perf_counter()
    processor = AutoProcessor.from_pretrained(directory, local_files_only=True, trust_remote_code=False, use_fast=False)
    model = AutoModel.from_pretrained(directory, local_files_only=True, trust_remote_code=False,
                                     torch_dtype=torch.float32, weights_only=True,
                                     use_safetensors=entry["weights"].endswith(".safetensors"),
                                     attn_implementation="eager").to("cpu").eval()
    loaded = time.perf_counter()
    assert next(model.parameters()).device.type == "cpu"
    assert next(model.parameters()).dtype == torch.float32
    manifest = json.loads((work / "dataset.json").read_text())
    process = psutil.Process()
    loaded_rss = process.memory_info().rss

    def encode_image(item):
        with Image.open(work / item["image"]) as image:
            inputs = processor(images=image.convert("RGB"), return_tensors="pt")
        result = model.get_image_features(**inputs)
        return torch.nn.functional.normalize(result.float(), dim=-1)

    def encode_text(query):
        inputs = processor(text=[f"a photo of {query}"], padding="max_length",
                           max_length=entry["text_length"], truncation=True, return_tensors="pt")
        return torch.nn.functional.normalize(model.get_text_features(**inputs).float(), dim=-1)

    with torch.inference_mode():
        start = time.perf_counter()
        encode_image(manifest[0])
        first_image = time.perf_counter()-start
        start = time.perf_counter()
        encode_text(QUERIES[0])
        first_text = time.perf_counter()-start
        for _ in range(3):
            encode_image(manifest[0]); encode_text(QUERIES[0])
        image_times, embeddings = [], []
        cpu_start = time.process_time()
        index_started = time.perf_counter()
        for item in manifest:
            start = time.perf_counter()
            embeddings.append(encode_image(item))
            image_times.append((time.perf_counter()-start)*1000)
        index_wall, index_cpu = time.perf_counter()-index_started, time.process_time()-cpu_start
        matrix = torch.cat(embeddings)
        text_times, search_times, rankings = [], [], {}
        cpu_start = time.process_time()
        query_started = time.perf_counter()
        for _ in range(5):
            for query in QUERIES:
                start = time.perf_counter()
                text = encode_text(query)
                text_times.append((time.perf_counter()-start)*1000)
                start = time.perf_counter()
                scores = (matrix @ text.T).flatten()
                order = torch.argsort(scores, descending=True)
                search_times.append((time.perf_counter()-start)*1000)
                rankings[query] = [{"index": int(i), "cosine": float(scores[i])} for i in order]
        query_wall, query_cpu = time.perf_counter()-query_started, time.process_time()-cpu_start
    np.save(work/f"{key}-{repetition}-embeddings.npy", matrix.numpy(), allow_pickle=False)
    usage = resource.getrusage(resource.RUSAGE_SELF)
    result = {
        "model": key, "repo": entry["repo"], "revision": entry["revision"], "repetition": repetition,
        "runtime": "PyTorch CPU / Transformers (reference, not ONNX)", "dtype": "float32", "threads": threads,
        "images": len(manifest), "dimensions": matrix.shape[1], "batch_size": 1, "warmups": 3,
        "import_seconds": imported-started, "model_load_seconds": loaded-model_started,
        "process_start_to_loaded_seconds": loaded-started,
        "first_image_seconds": first_image, "first_text_seconds": first_text,
        "loaded_rss_bytes": loaded_rss, "final_rss_bytes": process.memory_info().rss,
        "peak_rss_bytes": usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024),
        "index_seconds": index_wall, "index_cpu_seconds": index_cpu,
        "index_cpu_percent_one_core_100": index_cpu/index_wall*100,
        "images_per_second": len(manifest)/index_wall, "image_ms_p50": statistics.median(image_times),
        "image_ms_p95": percentile(image_times, .95), "text_ms_p50": statistics.median(text_times),
        "text_ms_p95": percentile(text_times, .95), "vector_search_ms_p50": statistics.median(search_times),
        "query_wall_seconds": query_wall, "query_cpu_seconds": query_cpu,
        "total_cpu_seconds": usage.ru_utime+usage.ru_stime, "total_worker_seconds": time.perf_counter()-started,
        "rankings": rankings,
    }
    write_json(work/f"{key}-{repetition}.json", result)


def run(work, threads, repeats, max_rss_gib):
    import psutil
    verify_dataset(work)
    environment = os.environ | {
        "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1", "DO_NOT_TRACK": "1",
        "TOKENIZERS_PARALLELISM": "false", "OMP_NUM_THREADS": str(threads), "MKL_NUM_THREADS": str(threads),
        "OPENBLAS_NUM_THREADS": str(threads), "VECLIB_MAXIMUM_THREADS": str(threads),
    }
    frozen = subprocess.check_output([sys.executable, "-m", "pip", "freeze"], text=True)
    (work/"environment.txt").write_text(frozen)
    write_json(work/"hardware.json", {"platform": platform.platform(), "machine": platform.machine(),
        "processor": subprocess.check_output(["sysctl","-n","machdep.cpu.brand_string"],text=True).strip() if sys.platform=="darwin" else platform.processor(),
        "memory_bytes": psutil.virtual_memory().total, "logical_cpus": psutil.cpu_count(),
        "python": sys.version, "threads": threads, "repeats": repeats,
        "packages": {package:importlib.metadata.version(package) for package in ["torch","transformers","Pillow","numpy","psutil"]}})
    for key in MODELS:
        for repetition in range(repeats):
            output=work/f"{key}-{repetition}.json"
            if output.exists():
                raise RuntimeError(f"Refusing to overwrite an existing benchmark result: {output}")
            print(f"Benchmarking {key}, fresh process {repetition+1}/{repeats}", flush=True)
            with (work/f"{key}-{repetition}.log").open("w") as log:
                command=[sys.executable,str(Path(__file__).resolve()),"--work",str(work),"worker","--model",key,"--repetition",str(repetition),"--threads",str(threads)]
                process=subprocess.Popen(command,env=environment,stdout=log,stderr=log)
                monitor=psutil.Process(process.pid); peak=0; began=time.monotonic()
                try:
                    while process.poll() is None:
                        try:
                            rss=monitor.memory_info().rss
                            rss+=sum(child.memory_info().rss for child in monitor.children(recursive=True))
                            peak=max(peak,rss)
                        except psutil.NoSuchProcess:
                            pass
                        if peak>max_rss_gib*1024**3 or time.monotonic()-began>900:
                            raise RuntimeError("Benchmark exceeded RSS/time watchdog; terminating only its worker")
                        time.sleep(.05)
                    if process.returncode!=0:
                        raise RuntimeError(f"{key} failed; inspect {log.name}")
                finally:
                    if process.poll() is None:
                        process.kill(); process.wait()
            result=json.loads(output.read_text())
            result["monitored_peak_rss_bytes"]=peak
            result["monitor_wall_seconds"]=time.monotonic()-began
            write_json(output,result)
            print(f"{key}: {result['images_per_second']:.2f} images/s, peak RSS {result['peak_rss_bytes']/1024**3:.2f} GiB, text p50 {result['text_ms_p50']:.1f} ms",flush=True)
    verify_dataset(work)
    report(work)


def report(work):
    results={key:[json.loads(path.read_text()) for path in sorted(work.glob(f"{key}-[0-9]*.json"))] for key in MODELS}
    if any(not values for values in results.values()):
        raise RuntimeError("Cannot compare all three models until each has a successful run")
    summary={}
    labels=json.loads((work/"labels.json").read_text()) if (work/"labels.json").exists() else None
    for key,runs in results.items():
        inventory=json.loads((model_dir(key)/"benchmark-model.json").read_text())
        summary[key]={"repo":MODELS[key]["repo"],"revision":MODELS[key]["revision"],"runs":len(runs),
            "checkpoint_bytes":sum(file["bytes"] for file in inventory["files"]),
            **{field:statistics.median(run[field] for run in runs) for field in [
                "images_per_second","image_ms_p50","image_ms_p95","text_ms_p50","text_ms_p95","vector_search_ms_p50",
                "model_load_seconds","process_start_to_loaded_seconds","loaded_rss_bytes","index_cpu_percent_one_core_100"]},
            "max_peak_rss_bytes":max(run["peak_rss_bytes"] for run in runs)}
        if labels:
            evaluations={}
            for query,positive_groups in labels["positives"].items():
                ranked_groups=[]
                for hit in runs[0]["rankings"][query]:
                    group=labels["groups"][str(hit["index"])]
                    if group not in ranked_groups:ranked_groups.append(group)
                found=0;precision_sum=0
                for rank,group in enumerate(ranked_groups,1):
                    if group in positive_groups:
                        found+=1;precision_sum+=found/rank
                evaluations[query]={"average_precision":precision_sum/len(positive_groups),
                                    "top1_correct":ranked_groups[0] in positive_groups,
                                    "recall_at_3":sum(g in positive_groups for g in ranked_groups[:3])/len(positive_groups)}
            summary[key]["illustrative_relevance"]={"label_source":labels["label_source"],"queries":evaluations,
                "scene_groups":len(set(labels["groups"].values())),
                "mean_average_precision":statistics.mean(v["average_precision"] for v in evaluations.values()),
                "top1_queries_correct":sum(v["top1_correct"] for v in evaluations.values()),
                "query_count":len(evaluations)}
    write_json(work/"summary.json",summary)
    manifest=json.loads((work/"dataset.json").read_text())
    content=["<!doctype html><meta charset='utf-8'><title>Private semantic benchmark</title><style>body{font:15px system-ui;margin:32px}table{border-collapse:collapse}td,th{padding:10px;border:1px solid #ddd}.results{display:flex;gap:12px;flex-wrap:wrap}figure{margin:0;width:160px}img{width:160px;height:130px;object-fit:contain}figcaption{font-size:12px}h3{margin-top:25px}</style>",
        "<h1>Private semantic-search benchmark</h1><p>CPU-only, float32, batch 1, two inference threads. These are PyTorch reference measurements, not ONNX/server results. Fresh processes may have warm OS file caches. Query latency excludes PostgreSQL/network; vector ranking covers only this small sample. Similarity scores are not probabilities and should not be compared across models. No automatic relevance ground truth is assumed.</p>",
        "<table><tr><th>Model</th><th>Files MiB</th><th>Peak RSS GiB</th><th>Images/sec</th><th>Image p50 ms</th><th>Text p50 ms</th><th>Load s</th></tr>"]
    for key,value in summary.items():
        content.append(f"<tr><td>{html.escape(key)}</td><td>{value['checkpoint_bytes']/1024**2:.1f}</td><td>{value['max_peak_rss_bytes']/1024**3:.2f}</td><td>{value['images_per_second']:.2f}</td><td>{value['image_ms_p50']:.1f}</td><td>{value['text_ms_p50']:.1f}</td><td>{value['model_load_seconds']:.2f}</td></tr>")
    content.append("</table>")
    if labels:
        content.append("<h2>Illustrative relevance</h2><p>Small, manually labelled demo subset; duplicate JPEG/HEIC renditions collapse to one scene. Labels were assigned from the contact sheet before inference. Not an independently adjudicated retrieval benchmark. No horse/dog/cat photos are present, so animal-query accuracy cannot be assessed here.</p><table><tr><th>Model</th><th>Scene-level mAP</th><th>Correct top-1 queries</th></tr>")
        for key,value in summary.items():
            score=value["illustrative_relevance"]
            content.append(f"<tr><td>{key}</td><td>{score['mean_average_precision']:.3f}</td><td>{score['top1_queries_correct']}/{score['query_count']}</td></tr>")
        content.append("</table>")
    for query in QUERIES:
        content.append(f"<h2>{html.escape(query)}</h2>")
        for key in MODELS:
            content.append(f"<h3>{html.escape(key)}</h3><div class='results'>")
            for hit in results[key][0]["rankings"][query][:5]:
                item=manifest[hit["index"]]
                content.append(f"<figure><img src='{html.escape(item['image'],quote=True)}'><figcaption>Image {item['index']:02} · cosine {hit['cosine']:.3f}</figcaption></figure>")
            content.append("</div>")
    (work/"report.html").write_text("\n".join(content))
    print(json.dumps(summary,indent=2))
    print(f"Private visual ranking report: {work/'report.html'}")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work",type=Path,default=BASE/"run-1")
    commands=parser.add_subparsers(dest="command",required=True)
    commands.add_parser("prepare")
    downloader=commands.add_parser("download");downloader.add_argument("--model",choices=MODELS,action="append");downloader.add_argument("--dns-fallback",action="store_true")
    runner=commands.add_parser("run");runner.add_argument("--threads",type=int,default=2);runner.add_argument("--repeats",type=int,default=3);runner.add_argument("--max-rss-gib",type=float,default=6)
    internal=commands.add_parser("worker");internal.add_argument("--model",choices=MODELS,required=True);internal.add_argument("--repetition",type=int,required=True);internal.add_argument("--threads",type=int,default=2)
    commands.add_parser("report")
    args=parser.parse_args()
    work=args.work.resolve()
    if not work.is_relative_to((ROOT/"data").resolve()):
        parser.error("Private benchmark output must be inside ignored data/")
    work.mkdir(parents=True,exist_ok=True)
    if args.command=="prepare":prepare(work)
    elif args.command=="download":
        for key in args.model or MODELS:download(key,args.dns_fallback)
    elif args.command=="run":run(work,args.threads,args.repeats,args.max_rss_gib)
    elif args.command=="worker":worker(work,args.model,args.repetition,args.threads)
    else:report(work)


if __name__=="__main__":
    main()
