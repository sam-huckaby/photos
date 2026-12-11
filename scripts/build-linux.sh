#!/usr/bin/env bash
set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1
cd "$(dirname "$0")/.."
test "$(uname -s)" = Linux || { echo "Build this bundle on Linux; macOS binaries cannot be deployed." >&2; exit 1; }
case "$(rustc --version)" in
  "rustc 1.100.1 "*) ;;
  *) echo "Use the tested Rust 1.100.1 toolchain (operator installation required)." >&2; exit 1 ;;
esac
python3 -B scripts/release.py verify .
cargo build --locked --release
mkdir -p bin
test ! -e bin/photos || { echo "Refusing to overwrite an existing release binary." >&2; exit 1; }
cp target/release/photos bin/photos
chmod 755 bin/photos deploy/media-sandbox/ffmpeg deploy/media-sandbox/ffprobe deploy/visual-sandbox-python
python3 -B scripts/release.py seal . --execute
python3 -B scripts/release.py verify . --linux
