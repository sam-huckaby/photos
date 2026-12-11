#!/usr/bin/env bash
set -euo pipefail
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
publisher="${HUCKABY_PUBLISHER_DIR:-$HOME/development/app-store/publisher}"
[[ -f "$publisher/publish_release.py" ]] || { printf 'Shared publisher not found; set HUCKABY_PUBLISHER_DIR.\n' >&2; exit 1; }
exec python3 "$publisher/publish_release.py" --package family.huckaby.photos --android "$script_dir" "$@"
