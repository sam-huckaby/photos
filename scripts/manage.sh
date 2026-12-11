#!/usr/bin/env bash
# User-facing server entry point. Root operations are isolated in manage-server.py.
set -euo pipefail
cd "$(dirname "$0")/.."
die() { printf 'Photos management stopped: %s\n' "$*" >&2; exit 1; }
[[ "$(uname -s)" == Linux ]] || die 'server commands require Linux'
[[ "$(id -u)" != 0 ]] || die 'run make as your normal user, not sudo make'
case "${1:-}" in
  deploy-preview) exec sudo /usr/bin/python3 -B -I scripts/manage-server.py preview ;;
  status|logs) exec sudo /usr/bin/python3 -B -I scripts/manage-server.py "$1" ;;
  update|rollback|recover|source-preview|source-add|source-recover) ;;
  *) die 'expected deploy-preview, update, status, logs, rollback, recover, source-preview, source-add or source-recover' ;;
esac
command -v flock >/dev/null || die 'flock is required'
common="$(git rev-parse --git-common-dir)"
exec 9>"$common/photos-manage.lock"
flock -n 9 || die 'another Photos management/publish operation holds the checkout lock'
case "$1" in
  source-preview|source-add)
    [[ -n "${ROOT:-}" ]] || die 'supply ROOT=/absolute/source/path'
    args=("${1#source-}" --root "$ROOT" --access "${ACCESS:-read-only}")
    [[ "$1" != source-add ]] || args+=(--execute)
    sudo /usr/bin/python3 -B -I scripts/source-roots.py "${args[@]}"
    exit
    ;;
  source-recover)
    args=(recover --execute)
    [[ "${FINISH:-0}" == 0 || "${FINISH:-0}" == 1 ]] || die 'FINISH must be 0 or 1'
    [[ "${FINISH:-0}" != 1 ]] || args+=(--finish)
    sudo /usr/bin/python3 -B -I scripts/source-roots.py "${args[@]}"
    exit
    ;;
esac
sudo -v
if [[ "$1" == update ]]; then
  [[ -z "$(git status --porcelain --untracked-files=all)" ]] || die 'checkout has local work; preserve/review it first'
  git symbolic-ref --quiet HEAD >/dev/null || die 'check out the deployment branch, not a detached build'
  git rev-parse --verify '@{upstream}' >/dev/null || die 'configure a branch upstream first'
  git pull --ff-only
  [[ -z "$(git status --porcelain --untracked-files=all)" ]] || die 'checkout changed during pull; review it first'
  # Re-enter the implementation from the newly pulled revision, retaining fd 9.
  exec python3 -B scripts/checkout-update.py
fi
# Keep this user-owned shell (and fd 9's checkout lock) alive while sudo runs.
# sudo normally closes inherited descriptors, so exec would release that lock.
sudo /usr/bin/python3 -B -I scripts/manage-server.py "$1" \
  --backup-timeout "${PHOTOS_BACKUP_TIMEOUT:-3600}" --execute
