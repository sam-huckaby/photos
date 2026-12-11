# Local semantic-search reference benchmark

This is an optional, isolated experiment, not an enabled Photos feature or a
production-worker acceptance test. It does not modify the catalog or originals.
Private models, copied previews, rankings, and measurements stay under ignored
`data/semantic-benchmark/`.

## Compared checkpoints

- OpenAI CLIP ViT-B/32.
- Google SigLIP Base patch16, 224 pixels.
- Google SigLIP 2 Base patch16, 224 pixels.

Exact repository revisions are pinned in `scripts/benchmark_semantic.py`.
Downloads are explicit, checked against repository sizes and available LFS
SHA-256 hashes, and recorded in a local file inventory. Inference uses local
files only and disables Hugging Face network access and telemetry.

## Running

Use a supported Python (the initial experiment uses Python 3.13):

```sh
python3.13 -m venv data/semantic-benchmark/venv
data/semantic-benchmark/venv/bin/python -m pip install -r scripts/semantic-benchmark-requirements.txt
data/semantic-benchmark/venv/bin/python scripts/benchmark_semantic.py prepare
data/semantic-benchmark/venv/bin/python scripts/benchmark_semantic.py download
data/semantic-benchmark/venv/bin/python scripts/benchmark_semantic.py run --threads 2 --repeats 3 --max-rss-gib 6
```

Preparation expects the existing local PostgreSQL prototype and its 32 private
demo photo renditions. It uses a read-only query, verifies fixture/original
checksums, excludes video posters, and copies only existing bounded previews.
This is intentionally not an arbitrary production-library scanner.

If the official endpoint cannot resolve locally, the optional
`download --dns-fallback` obtains an address from Google's public DNS-over-HTTPS
resolver and applies it to individual curl requests. TLS verification remains
enabled; no system network configuration changes.

Each model runs sequentially in three fresh processes using CPU float32,
batch size one, two intra-operation threads and one inter-operation thread.
Three warmups precede image/text timings. The parent watches RSS every 50 ms,
terminating its worker if the configured memory threshold or 15-minute timeout
is exceeded. This is a watchdog, not a hard OS memory/CPU quota.

Use a fresh `--work data/semantic-benchmark/<name>` for another experiment;
the runner refuses to overwrite existing individual results.

## Interpretation

- `summary.json` contains aggregate measurements; `report.html` includes private
  top-five visual results; individual JSON/log files preserve each run.
- Peak RSS is process memory, not checkpoint size. Checkpoint totals include
  selected tokenizer/configuration files. Environment disk usage is separate.
- Fresh-process startup is not a cold-disk-cache test. Startup includes imports
  and checksum verification; model-load time is also reported separately.
- Image timing includes JPEG decoding and model preprocessing, not original
  HEIC decoding, preview generation, PostgreSQL writes, or vector indexing.
- Query timing measures text embedding separately from ranking the small
  in-memory sample. It is not end-to-end API or pgvector latency.
- Scores are cosine similarities, not probabilities or comparable confidence
  thresholds across models. An absent object still returns nearest neighbors.
- Optional private `labels.json` supports illustrative relevance scoring.
  Duplicate renditions collapse to one scene. Assistant-labelled demo scenes
  are not independent ground truth or evidence of general retrieval accuracy.
- PyTorch reference results do not establish ONNX/quantized-worker behavior,
  Linux-server performance, or deployable implementation resource limits.
- Model cards identify Google's checkpoints as Apache-2.0; OpenAI's CLIP
  repository is MIT. Installed package license declarations are recorded
  privately. Exact weights, tokenizer assets, runtime and transitive dependency
  distribution terms still require a release audit.

No server benchmark, deployment, model distribution, or production indexing
is authorized by this local experiment.
