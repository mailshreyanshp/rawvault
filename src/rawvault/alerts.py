"""Send optional notifications from the controller or workflow only."""

import argparse
import datetime
import json
import logging
import os
import pathlib
import re
import threading
import urllib.parse
from collections.abc import Mapping
from typing import Literal

import httpx

Delivery = Literal["sent", "failed", "disabled"]
ALERT_ENV_PREFIXES = ("HEALTHCHECKS_", "NTFY_", "PUSHOVER_", "TELEGRAM_")
_PRIVATE_PREFIXES = (
    *ALERT_ENV_PREFIXES,
    "VAULT_CLOUD_",
    "VAULT_MIRROR_",
    "AWS_",
    "CLOUDFLARE_",
    "GITHUB_TOKEN",
    "GH_TOKEN",
)
_PRIVATE_SUFFIXES = ("_API_KEY", "_TOKEN", "_PASSWORD", "_SECRET", "_PING_URL")
_WEB_LINK = re.compile(r"https?://[^\s<>'\"`]+", re.IGNORECASE)
_CREDENTIAL = re.compile(
    r"\b(?:(?:x-amz-[\w-]+|x-goog-[\w-]+|token|signature|api[_-]?key)"
    r"\s*[=:]\s*|bearer\s+)[^\s&;,]+",
    re.IGNORECASE,
)
_ACTIONS_URL = re.compile(
    r"https://github\.com/[a-zA-Z0-9][a-zA-Z0-9-]*/"
    r"[a-zA-Z0-9_.-]+/actions/runs/[0-9]+"
)
_FEED = re.compile(r"[a-z][a-z0-9_]{1,48}")
_NETWORK_LOG_LOCK = threading.Lock()


def actions_url(value: str | None) -> str | None:
    """Allow only canonical GitHub Actions run links in public outputs."""
    return value if value and _ACTIONS_URL.fullmatch(value) else None


def current_actions_url() -> str | None:
    """Derive a public run link from GitHub's controller environment."""
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    return actions_url(f"https://github.com/{repository}/actions/runs/{run_id}")


def redact(message: str, env: Mapping[str, str] | None = None) -> str:
    """Remove URLs, signed parameters, and configured credential values."""
    values = os.environ if env is None else env
    secrets = {
        value
        for key, value in values.items()
        if value
        and (
            key.upper().startswith(_PRIVATE_PREFIXES)
            or key.upper().endswith(_PRIVATE_SUFFIXES)
        )
    }
    for secret in sorted(secrets, key=len, reverse=True):
        message = message.replace(secret, "[redacted]")
    message = _CREDENTIAL.sub(
        "[redacted]", _WEB_LINK.sub("[redacted]", message)
    )
    return "\n".join(" ".join(line.split()) for line in message.splitlines())


def _https(endpoint: str) -> bool:
    if any(char.isspace() or ord(char) < 32 for char in endpoint):
        return False
    try:
        parts = urllib.parse.urlsplit(endpoint)
    except ValueError:
        return False
    return bool(
        parts.scheme == "https"
        and parts.hostname
        and parts.username is None
        and not parts.query
        and not parts.fragment
        and parts.path.strip("/")
    )


def _post(
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    content: bytes | None = None,
    form: Mapping[str, str] | None = None,
    payload: Mapping[str, object] | None = None,
    acknowledgement: tuple[str, object] | None = None,
    transport: httpx.BaseTransport | None = None,
) -> bool:
    # HTTPX logs request URLs and httpcore can log authorization headers.
    with _NETWORK_LOG_LOCK:
        previous = logging.root.manager.disable
        logging.disable(logging.CRITICAL)
        try:
            with httpx.Client(
                timeout=5.0, trust_env=False, transport=transport
            ) as client:
                response = client.post(
                    url,
                    headers=headers,
                    content=content,
                    data=form,
                    json=payload,
                )
                if not response.is_success:
                    return False
                if acknowledgement is None:
                    return True
                key, expected = acknowledgement
                body = response.json()
                return isinstance(body, dict) and body.get(key) == expected
        except (ValueError, httpx.HTTPError, httpx.InvalidURL):
            return False
        finally:
            logging.disable(previous)


def ping(feed_id: str, phase: str, diagnostic: str = "") -> bool:
    """Send a Healthchecks start, success, or short redacted failure ping."""
    endpoint = os.environ.get(
        f"HEALTHCHECKS_{feed_id.upper()}_PING_URL"
    ) or os.environ.get("HEALTHCHECKS_PING_URL")
    if not endpoint:
        return True
    if (
        not _https(endpoint)
        or urllib.parse.urlsplit(endpoint).netloc != "hc-ping.com"
    ):
        return False
    suffix = {"start": "/start", "success": "", "fail": "/fail"}[phase]
    body = redact(diagnostic)[:280].encode() if phase == "fail" else None
    return _post(f"{endpoint.rstrip('/')}{suffix}", content=body)


def notify(
    message: str,
    *,
    urgent: bool,
    review: bool = False,
    run_url: str | None = None,
    env: Mapping[str, str] | None = None,
    transport: httpx.BaseTransport | None = None,
) -> Delivery:
    """Try ntfy first, then Pushover for urgent and Telegram for digest."""
    values = os.environ if env is None else env
    safe = redact(message, values)[:3500]
    link = actions_url(run_url)
    endpoint = values.get("NTFY_TOPIC_URL", "")
    if endpoint and _https(endpoint):
        headers = {"Priority": "5" if urgent else "4" if review else "2"}
        if urgent:
            headers["Tags"] = "rotating_light,warning"
        if link:
            headers["Click"] = link
        if token := values.get("NTFY_TOKEN"):
            headers["Authorization"] = f"Bearer {token}"
        if _post(
            endpoint,
            headers=headers,
            content=safe.encode(),
            transport=transport,
        ):
            return "sent"
    if urgent or review:
        user = values.get("PUSHOVER_USER_KEY")
        app = values.get("PUSHOVER_APP_TOKEN")
        if user and app:
            fields = {
                "user": user,
                "token": app,
                "message": safe[:1024],
                "priority": "2",
                "retry": "300",
                "expire": "3600",
            }
            if review and not urgent:
                fields["priority"] = "1"
                fields.pop("retry")
                fields.pop("expire")
            if link:
                fields["url"] = link
            if _post(
                "https://api.pushover.net/1/messages.json",
                form=fields,
                acknowledgement=("status", 1),
                transport=transport,
            ):
                return "sent"
        return "failed" if endpoint or (user and app) else "disabled"
    token = values.get("TELEGRAM_BOT_TOKEN")
    chat = values.get("TELEGRAM_CHAT_ID")
    if token and chat and re.fullmatch(r"[0-9]+:[a-zA-Z0-9_-]+", token):
        text = f"{safe}\n{link}" if link else safe
        if _post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            payload={
                "chat_id": chat,
                "text": text,
                "disable_notification": True,
            },
            acknowledgement=("ok", True),
            transport=transport,
        ):
            return "sent"
    return "failed" if endpoint or (token and chat) else "disabled"


def _read(path: pathlib.Path | None) -> object:
    if path is None:
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _broken(rows: object) -> set[tuple[str, str]]:
    failures = set()
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict):
                continue
            feed = row.get("feed_id")
            profile = row.get("profile") or ""
            if (
                isinstance(feed, str)
                and _FEED.fullmatch(feed)
                and isinstance(profile, str)
                and (not profile or _FEED.fullmatch(profile))
                and row.get("error")
            ):
                failures.add((feed, profile))
    return failures


def endpoint_message(
    current: object, previous: object, excluded: set[str]
) -> str | None:
    """Describe failures absent from the preceding completed audit."""
    failures = _broken(current)
    if not failures:
        return "Endpoint audit failed without a failed endpoint record."
    disabled = set()
    if isinstance(current, list):
        disabled = {
            row["feed_id"]
            for row in current
            if isinstance(row, dict)
            and isinstance(row.get("feed_id"), str)
            and (
                row.get("enabled") is False
                or row.get("license_review_required") is True
            )
        }
    newly_broken = sorted(failures.difference(_broken(previous)))
    endpoints = [
        f"{feed} ({profile})" if profile else feed
        for feed, profile in newly_broken
        if feed not in excluded and feed not in disabled
    ]
    return (
        "Newly broken endpoints: " + ", ".join(endpoints) if endpoints else None
    )


def _ingest_message(feed: str, report_data: object) -> str:
    count = 0
    if isinstance(report_data, dict) and isinstance(
        report_data.get("observations"), list
    ):
        count = sum(
            isinstance(row, dict) and row.get("status") == "quarantined"
            for row in report_data["observations"]
        )
    kind = "quarantined" if count else "probe_failure"
    subject = f"{kind} for {feed}" if _FEED.fullmatch(feed) else kind
    return f"{subject}. Quarantined resources: {count}."


def _digest(data: object) -> str:
    if not isinstance(data, dict) or not isinstance(data.get("feeds"), list):
        raise ValueError("Dashboard digest requires a valid status report")
    lines = ["Rawvault daily archive digest"]
    for row in data["feeds"]:
        if not isinstance(row, dict):
            continue
        feed = row.get("feed_id")
        status = row.get("status")
        if not isinstance(feed, str) or not _FEED.fullmatch(feed):
            continue
        if status == "EXCLUDED":
            continue
        safe_status = (
            status
            if status in ("OK", "STALE", "QUARANTINED", "FAILED")
            else "UNKNOWN"
        )
        changed = row.get("last_changed_at")
        changed_at = "—"
        if isinstance(changed, str):
            try:
                changed_at = datetime.datetime.fromisoformat(
                    changed
                ).isoformat()
            except ValueError:
                pass
        count = row.get("runs_last_24h")
        size = row.get("latest_bytes")
        delta = row.get("delta_bytes")
        counts = str(count) if type(count) is int else "—"
        bytes_now = f"{size:,} B" if type(size) is int else "—"
        change = f"{delta:+,} B" if type(delta) is int else "—"
        warning = (
            " · content change lag" if row.get("change_warning") is True else ""
        )
        lines.append(
            f"{feed} {safe_status} · {counts} runs · {bytes_now} · Δ {change}"
            f" · changed {changed_at}{warning}"
        )
    return "\n".join(lines)


def main() -> int:
    """Read safe workflow inputs and deliver at most one notification."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "kind",
        choices=(
            "ingest",
            "compact",
            "provenance",
            "poll",
            "endpoint",
            "digest",
            "test",
            "heartbeat",
        ),
    )
    parser.add_argument("--feed", default="")
    parser.add_argument("--report", type=pathlib.Path)
    parser.add_argument("--previous", type=pathlib.Path)
    parser.add_argument("--exclude", default="")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--phase", choices=("start", "success", "fail"))
    args = parser.parse_args()
    if args.kind == "heartbeat":
        if args.phase is None:
            parser.error("heartbeat requires --phase")
        if args.dry_run:
            print("Poller heartbeat preview")
            return 0
        return int(not ping("poll_feeds", args.phase, "Poll planner failed"))
    record = _read(args.report)
    message: str | None
    if args.kind == "endpoint":
        excluded = {part.strip() for part in args.exclude.split(",")}
        message = endpoint_message(record, _read(args.previous), excluded)
    elif args.kind == "ingest":
        message = _ingest_message(args.feed, record)
    elif args.kind == "compact":
        message = "Rawvault catalog compaction failed."
    elif args.kind == "provenance":
        message = "Rawvault provenance workflow failed."
    elif args.kind == "poll":
        message = "Rawvault poll planner failed."
    elif args.kind == "digest":
        try:
            message = _digest(record)
        except ValueError:
            print("Could not build a digest from the dashboard report.")
            return 1
    else:
        message = "Rawvault test alert. Operator verification only."
    if not message:
        return 0
    urgent = args.kind != "digest"
    if args.dry_run:
        print(
            json.dumps(
                {"priority": 5 if urgent else 2, "message": redact(message)}
            )
        )
        return 0
    if (
        notify(message, urgent=urgent, run_url=current_actions_url())
        == "failed"
    ):
        print("Configured notification providers did not accept the alert.")
        return 1
    return 0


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


if __name__ == "__main__":
    raise SystemExit(main())
