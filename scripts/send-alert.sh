#!/usr/bin/env bash
# Keep notification delivery available if archive dependency setup failed.
set -euo pipefail

if [[ -x .venv/bin/python ]] && .venv/bin/python -c 'import httpx' 2>/dev/null; then
  exec .venv/bin/python src/rawvault/alerts.py "$@"
fi

alert_venv="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/rawvault-alert-venv"
if ! python3 -m venv "$alert_venv" >/dev/null 2>&1 ||
  ! "$alert_venv/bin/python" -m pip --disable-pip-version-check install \
    --timeout 10 --retries 1 'httpx==0.29.0' >/dev/null 2>&1; then
  echo 'Could not initialize the fallback notification transport.' >&2
  exit 1
fi
exec "$alert_venv/bin/python" src/rawvault/alerts.py "$@"
