#!/usr/bin/env bash
set -euo pipefail
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
code=""
name=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --version-code) code="${2:?Missing version code}"; shift 2 ;;
    --version-name) name="${2:?Missing version name}"; shift 2 ;;
    --help) printf 'Usage: build-release.sh --version-code INTEGER --version-name VERSION\nSigning uses PHOTOS_KEYSTORE, PHOTOS_STORE_PASSWORD, PHOTOS_KEY_ALIAS, PHOTOS_KEY_PASSWORD.\n'; exit 0 ;;
    *) printf 'Unknown argument: %s\n' "$1" >&2; exit 1 ;;
  esac
done
[[ "$code" =~ ^[1-9][0-9]*$ && -n "$name" ]] || { printf 'Provide a positive --version-code and --version-name.\n' >&2; exit 1; }
: "${PHOTOS_KEYSTORE:?Set a permanent local keystore path}"
: "${PHOTOS_STORE_PASSWORD:?Set keystore password in the environment}"
: "${PHOTOS_KEY_ALIAS:?Set signing key alias}"
: "${PHOTOS_KEY_PASSWORD:?Set signing key password in the environment}"
[[ -f "$PHOTOS_KEYSTORE" ]] || { printf 'Keystore not found.\n' >&2; exit 1; }
destination="$script_dir/app/build/outputs/apk/release/family.huckaby.photos_${code}.apk"
[[ ! -e "$destination" ]] || { printf 'Artifact already exists. Preserve it and retry publication using --apk instead.\n' >&2; exit 1; }
"$script_dir/gradlew" -p "$script_dir" :app:testDebugUnitTest :app:assembleRelease \
  "-PphotosVersionCode=$code" "-PphotosVersionName=$name"
cp -n "$script_dir/app/build/outputs/apk/release/app-release.apk" "$destination"
printf 'Built signed artifact: %s\n' "$destination"
