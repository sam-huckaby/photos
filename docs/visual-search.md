# Optional local visual search

Visual search recognizes image/text similarity using the pinned OpenAI CLIP
ViT-B/32 checkpoint. It is separate from existing filename/description search.
There are no hosted inference requests, automatic model downloads, face
recognition, OCR, or video/Live Photo indexing in this first version.

## Configuration

Both gates must be deliberately enabled:

1. Configure the server's local Python runtime, worker script and model artifact.
2. The library owner selects **Enable visual search and index photos** under
   **Settings → Processing and Imports → Visual search**.
   A confirmation dialog explains background processing, CPU/memory use and local
   privacy. Only **Enable and start indexing** sends the enable request; Cancel,
   Escape and closing the dialog leave the library disabled.

Without `PHOTOS_VISUAL_MODEL`, no inference subprocess starts and no library
can enable the feature. Normal browsing and filename search continue to work.
PostgreSQL requires pgvector installed in `public` before application migrations
if the application role cannot create extensions. No ANN index is required.

For this local development installation:

```sh
# Explicitly creates a separate, verified copy of the already-downloaded model.
data/semantic-benchmark/venv/bin/python scripts/prepare-visual-model.py
```

The preparer refuses existing destinations, checks the pinned benchmark
inventory and hashes, and preserves a 1 GiB free-space reserve. It never reads
personal source folders. Model artifacts and worker measurements belong in
ignored `data/`, never Git.

Configure these variables for a deliberate future server start:

```sh
PHOTOS_VISUAL_MODEL=/absolute/path/to/verified/visual-model
PHOTOS_VISUAL_PYTHON=/absolute/path/to/venv/bin/python
PHOTOS_VISUAL_WORKER=/absolute/path/to/scripts/visual-worker.py
PHOTOS_VISUAL_THREADS=2
PHOTOS_VISUAL_RSS_MIB=2048
```

Install `scripts/visual-worker-requirements.txt` into a separate supported
Python virtual environment (tested with Python 3.13). The current deployment
worker uses the same pinned reference framework, CPU float32, slow processor,
77-token text input and 224-pixel CLIP crop. There is no ONNX conversion in this
version. Changing weights/tokenizer/preprocessing requires a new model/pipeline
key and explicit indexing work, not silently reusing incompatible vectors.
The worker checks the pinned inference/processor/tokenizer package versions at
startup rather than silently accepting a different preprocessing implementation.
The manifest is an integrity inventory, not a signed supply-chain attestation;
operators must trust and audit its source.

## Processing and resource controls

- Only bounded existing JPEG previews are read; originals are never opened by
  the inference worker. The worker rejects images over 1600 pixels per side,
  files over 16 MiB, oversized queries and invalid embeddings.
- A separate CPU-only subprocess serves serialized JSONL requests. It receives
  no database URL, API token, or inherited provider credentials. Hugging Face
  offline flags, local-files-only loading, no remote code and weights-only
  checkpoint loading are enforced.
- Threads default to two, configurable from one to four. CPU threads and nice
  priority are **not** a hard CPU percentage quota.
- A Python RSS watchdog samples every 100 ms and exits above its configured
  budget. The Rust supervisor bounds requests/responses and kills/unloads a
  worker after a 60-second request timeout or invalid response.
- RSS monitoring is **not** a hard OS memory cap. The optional worker is a child
  of the Photos service; the example systemd service limits the **whole service
  cgroup**, not a separate inference-only cgroup. Its existing 2 GiB service cap
  needs workload validation before enabling the model alongside media parsers.
- Indexing processes one photo per tick, with a 500 ms yield between ticks.
  Text search shares the serialized worker; busy requests get 503 and background
  indexing defers instead of marking contention as corrupt media.
- Model memory unloads after 60 seconds of inactivity. The first query/index
  operation after unloading pays model startup/checksum-verification costs.
- Index claims stop below the configured application-data free-space reserve.
  This does not measure a remote PostgreSQL volume; monitor database capacity
  independently. Failed jobs require explicit retry and do not hot-loop.
- Worker/protocol failures also open a shared 60-second cooldown, deferring other
  queued photos instead of repeatedly launching a broken runtime. Explicit retry
  clears the cooldown after the operator fixes the cause.

The worker has no network client in its inference path, but offline framework
flags are not an OS network sandbox. Host parser/network isolation and a bounded
Linux resource benchmark remain deployment gates.

For Linux, an optional fail-closed `deploy/visual-sandbox-python` launcher now
supplies a separate bubblewrap namespace with only the isolated runtime, model
and read-only preview cache. Configure `/etc/photos-visual-sandbox.json` and test
it on the actual host; local Mac command-construction tests do not establish
Linux isolation. The direct Python path used by the Mac demo is not sandboxed
this way. The runtime version check accepts the CPU-only Linux `+cpu` wheel.

## Persistent incremental indexing

`visual_settings` stores per-library enable/pause state. `visual_jobs` stores
per-asset/rendition/model status, attempts, generation and errors.
`visual_embeddings` stores normalized 512-dimensional vectors and the exact
preview checksum used for inference.

Explicit enable/index performs a catalog backfill of missing photo previews.
Backfill intent/cursor are durable; each batch examines at most 256 matching
previews and waits when a library already has 256 active queued jobs. Discovery
and inference both honor pause and the application-data reserve.
There is no startup full-library rescan or automatic full reindex.
Database triggers durably enqueue newly created/current previews for opted-in
libraries, even if the browser closes. Disabled/paused libraries do not run
jobs. Libraries which previously opted in may accumulate pending invalidations
while disabled so old vectors cannot silently become current on re-enable.
Previews not yet generated are shown separately in progress.

Changed previews increment a generation, immediately excluding older vectors.
Only current, ready, non-trashed renditions can claim or publish embeddings;
completion checks generation again. Deleting previews removes their jobs and
vectors. Server startup recovers interrupted `running` jobs to `pending`.
Restart tests must not call recovery while a live worker is running.
Abandoned running claims older than five minutes are also requeued during normal
ticks, covering transient database errors while publishing a result.

Disabling hides search and stops new claims but retains derived data.
Pausing stops indexing after the current request; existing vectors stay
searchable. A disable during inference prevents publishing its result.
There is no purge-all-derived-data button or scheduling UI yet.

## Search and authorization

The web search-mode selector explicitly switches between **Filename /
description** and **Visual search**. Visual results use relevance order with
no date grouping, chronological sorting, or timeline scrubber. Up to 100 matches
are shown, with ordinary per-item selection/actions. There is no “select all
matching” operation that could accidentally act on a filename-filtered library.

`POST /api/v1/visual/search`:

```json
{
  "query": "a horse",
  "filter": { "library_id": "LIBRARY_ID", "favorite": true },
  "limit": 100
}
```

Returns `items` (standard assets plus cosine `similarity`), `next_cursor: null`,
`limit`, and `model_key`. Queries stay in POST bodies, not query-string URLs.
Limits are 1–200; queries are 1–1000 UTF-8 bytes (the browser caps input at 250
characters). CLIP input is truncated at 77 tokens.

Library membership, token library/album scope and collection filters apply
before exact cosine ranking. Default archive exclusion and explicit
`include_archived`/`archived` behavior match the asset API. Membership and active
library settings are checked again in the ranking SQL after text inference.
Trash, filename `q`, and cursors are rejected. No vector is accepted from a
client. Status requires an account token and library membership; controls
require the library owner's account.

Nearest neighbors are not object detections. An absent horse can still return
unrelated photos; scores are not probabilities. There is no calibrated absence
threshold. Missing/not-yet-indexed photos do not appear, and this initial exact
search has no ANN acceleration or pagination. Large-library latency still needs
measurement.

## Backup and validation

Native PostgreSQL dumps include all visual tables. Portable backups
preserve library visual settings, not derived jobs/vectors/model artifacts.
Portable restore disables visual settings; explicitly re-enable to rebuild
after previews regenerate. Indexed source snapshots now use complete source-tree/
Trash inventories and explicit isolated root mappings; see `server-handoff.md`.

Tests and measurements:

```sh
python3 scripts/check.py
python3 scripts/check.py --test system visual_actual -- --ignored --nocapture
data/semantic-benchmark/venv/bin/python scripts/benchmark_visual_worker.py
# Actual browser inference test, using only the disposable E2E database/copies:
PHOTOS_VISUAL_MODEL="$PWD/data/visual-model" \
PHOTOS_VISUAL_PYTHON="$PWD/data/semantic-benchmark/venv/bin/python" \
PHOTOS_VISUAL_WORKER="$PWD/scripts/visual-worker.py" \
npm run test:e2e --prefix web
```

The ignored integration test uses three private fixture copies, actual CLIP
inference, authorized pgvector search, persistent reuse after model reload,
and a deliberately undersized RSS budget. Regular tests use a clearly labelled
protocol fixture for failure/recovery/filter cases, not for relevance claims.
The optional browser test checks background indexing after its initiating window
closes. `benchmark_visual_worker.py` measures the deployable subprocess on 32
copied previews; it is not an end-to-end HTTP/database or Linux-server benchmark.

OpenAI's CLIP repository is MIT; the exact Hugging Face checkpoint does not
include a separate license file. Release review must verify weight/tokenizer
rights as well as model-card limitations and runtime/transitive notices.
Google and Apple checkpoints from the experiment are not used by this feature.
No model weights are bundled or published by this implementation.
