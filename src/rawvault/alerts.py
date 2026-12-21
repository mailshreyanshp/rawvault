"""Store local run summaries and send optional core-only check-ins."""

import json
import os
import pathlib
import urllib.parse
from collections.abc import Mapping

import httpx


def ping(feed_id: str, phase: str) -> bool:
    """Send one check-in to an explicitly configured Healthchecks endpoint."""
    endpoint = os.environ.get(
        f"HEALTHCHECKS_{feed_id.upper()}_PING_URL"
    ) or os.environ.get("HEALTHCHECKS_PING_URL")
    if not endpoint:
        return True
    try:
        url = urllib.parse.urlsplit(endpoint)
        if (
            url.scheme != "https"
            or url.netloc != "hc-ping.com"
            or url.query
            or url.fragment
            or not url.path.strip("/")
        ):
            return False
        suffix = {"start": "/start", "success": "", "fail": "/fail"}[phase]
        with httpx.Client(trust_env=False, timeout=5.0) as client:
            response = client.post(f"{endpoint.rstrip('/')}{suffix}")
            return response.is_success
    except (ValueError, httpx.HTTPError):
        return False


def report(
    vault: pathlib.Path, run_id: str, details: Mapping[str, object]
) -> None:
    """Write an operator-readable report containing public run metadata."""
    directory = vault / "reports"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{run_id}.json").write_text(
        json.dumps(dict(details), sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
