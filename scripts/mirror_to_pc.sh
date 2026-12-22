#!/usr/bin/env bash
set -euo pipefail

if (( $# > 2 )); then
    printf 'Usage: bash %s [remote:bucket] [local-directory]\n' "$0" >&2
    exit 2
fi

remote=${1:-rawvault:rawvault-prod}
project_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
destination=${2:-"$project_root/data"}

if [[ ! $remote =~ ^[a-zA-Z0-9_][a-zA-Z0-9_.-]*:[a-z0-9][a-z0-9.-]*$ ]]; then
    printf 'Expected a configured rclone remote and bucket.\n' >&2
    exit 2
fi
if [[ $destination != /* ]]; then
    destination="$PWD/$destination"
fi

rclone copy --immutable --checksum \
    --include '/blobs/**' --include '/ledger/**' \
    --include '/provenance/licenses/**' --include '/provenance/timestamps/**' -- "$remote" "$destination"
