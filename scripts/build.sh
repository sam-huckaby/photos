#!/usr/bin/env bash
# Portable local validation. Never deploys, signs, installs tools or opens media.
set -euo pipefail
cd "$(dirname "$0")/.."
[[ "$(id -u)" != 0 ]] || { echo 'Run builds as your normal user, not sudo.' >&2; exit 1; }
for tool in cargo rustc npm python3; do
  command -v "$tool" >/dev/null || { echo "Missing $tool on PATH; activate your existing tooling before building." >&2; exit 1; }
done
export CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS:-2}"
[[ "$CARGO_BUILD_JOBS" =~ ^[1-9][0-9]*$ && "$CARGO_BUILD_JOBS" -le 64 ]] \
  || { echo 'CARGO_BUILD_JOBS must be 1–64.' >&2; exit 1; }
export PYTHONDONTWRITEBYTECODE=1
npm ci --prefix web
npm test --prefix web -- --maxWorkers=2
npm run build --prefix web
python3 -B -m unittest discover -s scripts -p 'test_*.py'
cargo fmt --check
cargo test --locked --lib
cargo build --locked --release
