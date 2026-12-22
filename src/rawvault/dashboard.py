"""Build a static archive health report from compacted event metadata."""

import contextlib
import dataclasses
import datetime
import html
import json
import pathlib
import sqlite3
from collections.abc import Mapping
from typing import Literal

import pydantic

import rawvault.alerts
import rawvault.config
import rawvault.contracts
import rawvault.ledger
import rawvault.polling
import rawvault.storage.local

type FeedStatus = Literal["OK", "STALE", "QUARANTINED", "FAILED", "EXCLUDED"]
_HEALTHY = frozenset({"archived", "verified", "unchanged"})


@dataclasses.dataclass(slots=True)
class _Day:
    date: str
    runs: int = 0
    failed_runs: int = 0
    quarantined_runs: int = 0
    latest_bytes: int | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class FeedSummary:
    """Allowlisted archive fields safe for static publication."""

    feed_id: str
    status: FeedStatus
    last_checked_at: str | None
    last_success_at: str | None
    last_changed_at: str | None
    change_warning: bool
    change_warn_hours: int
    next_probe_due_at: str | None
    current_probe_interval_hours: int | None
    consecutive_unchanged_polls: int
    probe_outcome: rawvault.ledger.ProbeOutcome | None
    latest_bytes: int | None
    prev_bytes: int | None
    delta_bytes: int | None
    delta_pct: float | None
    latest_sha256_prefix: str | None
    consecutive_failures: int
    size_anomaly: bool
    runs_last_24h: int
    latest_workflow_run: str | None
    history: tuple[_Day, ...]


@dataclasses.dataclass(slots=True)
class _State:
    blobs: dict[str, tuple[str, int]] = dataclasses.field(default_factory=dict)
    faults: dict[str, tuple[str, int]] = dataclasses.field(default_factory=dict)
    history: dict[str, _Day] = dataclasses.field(default_factory=dict)
    checked: datetime.datetime | None = None
    succeeded: datetime.datetime | None = None
    changed: datetime.datetime | None = None
    latest_bytes: int | None = None
    prev_bytes: int | None = None
    sha_prefix: str | None = None
    expected_drop: bool = False
    run_failures: int = 0
    runs_last_24h: int = 0
    workflow_url: str | None = None
    probe: rawvault.ledger.ProbeState = dataclasses.field(
        default_factory=rawvault.ledger.ProbeState
    )

    def apply(
        self, event: rawvault.ledger.RunEvent, now: datetime.datetime
    ) -> None:
        """Replay one completed attempt without retaining source fields."""
        at = datetime.datetime.fromisoformat(event.finished_at).astimezone(
            datetime.UTC
        )
        if link := rawvault.alerts.actions_url(event.workflow_run_url):
            self.workflow_url = link
        healthy = False
        changed = []
        for item in event.observations:
            if item.status == "deferred":
                continue
            self.checked = at
            if item.status in {"failed", "quarantined"}:
                self.faults[item.resource_id] = (
                    item.status,
                    max(1, item.consecutive_failures),
                )
            elif item.status in _HEALTHY:
                self.faults.pop(item.resource_id, None)
                healthy = True
            if (
                item.status == "archived"
                and item.sha256
                and item.size is not None
            ):
                identity = (item.sha256, item.size)
                if self.blobs.get(item.resource_id) != identity:
                    self.blobs[item.resource_id] = identity
                    self.sha_prefix = item.sha256[:12]
                    changed.append(item)
        if changed:
            self.prev_bytes = self.latest_bytes
            self.latest_bytes = sum(size for _, size in self.blobs.values())
            self.changed = at
            self.expected_drop = all(
                rawvault.contracts.EXPECTED_SIZE_DROP_TAG in item.tags
                for item in changed
            )
        if event.status != "ok":
            self.checked = at
            self.run_failures += 1
        elif healthy:
            self.run_failures = 0
            if not self.faults:
                self.succeeded = at
        self.probe = rawvault.polling.replay(self.probe, event)
        if event.probe_state is not None:
            self.checked = at
            self.run_failures = self.probe.consecutive_failures
            if self.probe.last_success_at is not None:
                self.succeeded = rawvault.ledger.parse_time(
                    self.probe.last_success_at
                )
        self.runs_last_24h += int(at >= now - datetime.timedelta(hours=24))
        if at.date() >= now.date() - datetime.timedelta(days=29):
            date = at.date().isoformat()
            day = self.history.setdefault(date, _Day(date))
            day.runs += 1
            day.failed_runs += int(event.status != "ok")
            day.quarantined_runs += int(
                any(item.status == "quarantined" for item in event.observations)
            )
            day.latest_bytes = self.latest_bytes

    def _status(self, feed: rawvault.config.FeedConfig) -> FeedStatus:
        if not feed.enabled or feed.license_review_required:
            return "EXCLUDED"
        if any(status == "quarantined" for status, _ in self.faults.values()):
            return "QUARANTINED"
        if self.run_failures or self.faults:
            return "FAILED"
        if self.succeeded is None:
            return "STALE"
        return "OK"

    def summary(
        self,
        feed: rawvault.config.FeedConfig,
        now: datetime.datetime,
        threshold: float,
    ) -> FeedSummary:
        """Build the public view and represent a missing baseline."""
        delta = None
        pct = None
        if self.latest_bytes is not None and self.prev_bytes is not None:
            delta = self.latest_bytes - self.prev_bytes
            if self.prev_bytes:
                pct = delta / self.prev_bytes * 100
        anomaly = bool(
            pct is not None
            and abs(pct) >= threshold
            and not (pct < 0 and self.expected_drop)
        )
        status = self._status(feed)
        changed_at = self.changed.isoformat() if self.changed else None
        probe = self.probe
        due = rawvault.polling.deadline(feed, probe)
        return FeedSummary(
            feed_id=feed.feed_id,
            status=status,
            last_checked_at=self.checked.isoformat() if self.checked else None,
            last_success_at=self.succeeded.isoformat()
            if self.succeeded
            else None,
            last_changed_at=changed_at,
            change_warning=status != "EXCLUDED"
            and rawvault.polling.change_warning(feed, changed_at, now),
            change_warn_hours=feed.change_warn_hours,
            next_probe_due_at=due.isoformat() if due is not None else None,
            current_probe_interval_hours=probe.current_probe_interval_hours,
            consecutive_unchanged_polls=probe.consecutive_unchanged_polls,
            probe_outcome=probe.outcome,
            latest_bytes=self.latest_bytes,
            prev_bytes=self.prev_bytes,
            delta_bytes=delta,
            delta_pct=round(pct, 2) if pct is not None else None,
            latest_sha256_prefix=self.sha_prefix,
            consecutive_failures=max(
                self.run_failures,
                max((count for _, count in self.faults.values()), default=0),
            ),
            size_anomaly=anomaly,
            runs_last_24h=self.runs_last_24h,
            latest_workflow_run=self.workflow_url,
            history=tuple(self.history.values()),
        )


def _events(catalog: pathlib.Path) -> list[rawvault.ledger.RunEvent]:
    try:
        with contextlib.closing(
            sqlite3.connect(catalog.resolve().as_uri() + "?mode=ro", uri=True)
        ) as connection:
            events = [
                rawvault.ledger.RunEvent.model_validate_json(payload)
                for (payload,) in connection.execute(
                    "SELECT event_json FROM runs"
                )
            ]
    except (sqlite3.Error, pydantic.ValidationError):
        raise ValueError(
            "Could not read the compacted archive catalog"
        ) from None
    return sorted(events, key=rawvault.ledger.sort_key)


def _display(value: object) -> str:
    return html.escape(str(value) if value is not None else "—")


def _card(row: FeedSummary) -> str:
    link = rawvault.alerts.actions_url(row.latest_workflow_run)
    run = f'<a href="{html.escape(link)}">Actions run</a>' if link else "—"
    pct = f"{row.delta_pct:+.2f}%" if row.delta_pct is not None else "—"
    anomaly = (
        '<strong class="warning">Unexpected size swing</strong>'
        if row.size_anomaly
        else ""
    )
    lag = (
        '<p class="warning">Content change lag</p>'
        if row.change_warning
        else ""
    )
    fields = (
        ("Last checked (UTC)", row.last_checked_at),
        ("Last success (UTC)", row.last_success_at),
        ("Last changed (UTC)", row.last_changed_at),
        ("Next probe due (UTC)", row.next_probe_due_at),
        ("Probe interval (hours)", row.current_probe_interval_hours),
        ("Consecutive unchanged polls", row.consecutive_unchanged_polls),
        ("Last probe outcome", row.probe_outcome),
        ("Latest bytes", row.latest_bytes),
        ("Previous bytes", row.prev_bytes),
        ("Change in bytes", row.delta_bytes),
        ("Size change", pct),
        ("Latest SHA-256 prefix", row.latest_sha256_prefix),
        ("Consecutive failures", row.consecutive_failures),
    )
    metrics = "".join(
        f"<dt>{label}</dt><dd>{_display(value)}</dd>" for label, value in fields
    )
    history = (
        "".join(
            f"<tr><td>{_display(day.date)}</td><td>{day.runs}</td>"
            f"<td>{day.failed_runs}</td><td>{day.quarantined_runs}</td>"
            f"<td>{_display(day.latest_bytes)}</td></tr>"
            for day in reversed(row.history)
        )
        or '<tr><td colspan="5">No durable runs in this window</td></tr>'
    )
    return (
        f"<article><h2>{_display(row.feed_id)}</h2>"
        f'<p class="state" data-status="{_display(row.status)}">'
        f"{_display(row.status)}</p>{lag}{anomaly}<dl>{metrics}"
        f"<dt>Latest workflow run</dt><dd>{run}</dd></dl>"
        "<details><summary>30-day history</summary><table><thead><tr>"
        "<th>UTC date</th><th>Runs</th><th>Failed</th><th>Quarantined</th>"
        f"<th>Bytes</th></tr></thead><tbody>{history}</tbody></table>"
        "</details></article>"
    )


def _html(rows: list[FeedSummary], timestamp: str) -> str:
    cards = "".join(_card(row) for row in rows)
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="robots" content="noindex">'
        "<title>Rawvault status</title><style>"
        "*{box-sizing:border-box}body{margin:auto;max-width:76rem;padding:1rem;"
        "background:#f3f6fa;color:#17243b;font:1rem/1.5 system-ui,sans-serif}"
        "h1{line-height:1.15}h2{font-size:1.15rem;overflow-wrap:anywhere}"
        "a{color:#1849a9}main{display:grid;gap:1rem;grid-template-columns:"
        "repeat(auto-fit,minmax(min(100%,29rem),1fr))}article{min-width:0;"
        "background:white;border:1px solid #cad5e8;border-radius:.65rem;"
        "padding:1rem}dl{display:grid;grid-template-columns:1fr 1fr;gap:.25rem;"
        "font-variant-numeric:tabular-nums}dd{margin:0;overflow-wrap:anywhere}"
        ".state{font-weight:700;color:#334155}"
        ".state[data-status=OK]{color:#166534}"
        ".warning,.state[data-status=STALE]{color:#92400e}"
        ".state[data-status=FAILED],"
        ".state[data-status=QUARANTINED]{color:#991b1b}"
        "summary{cursor:pointer}"
        "table{width:100%;font-size:.85rem;text-align:left;"
        "border-collapse:collapse;margin-top:.5rem}td,th{padding:.2rem;"
        "border-bottom:1px solid #e2e8f0;overflow-wrap:anywhere}"
        "</style></head><body><header><h1>Rawvault status</h1>"
        f"<p>Snapshot {_display(timestamp)} · "
        '<a href="status.json">JSON</a></p>'
        f"</header><main>{cards}</main></body></html>\n"
    )


def build(
    catalog: pathlib.Path,
    output: pathlib.Path,
    feeds: Mapping[str, rawvault.config.FeedConfig],
    threshold: float,
    *,
    now: datetime.datetime | None = None,
) -> None:
    """Publish two static files with selected event metadata."""
    as_of = (now or datetime.datetime.now(datetime.UTC)).astimezone(
        datetime.UTC
    )
    states = {feed_id: _State() for feed_id in feeds}
    for event in _events(catalog):
        if state := states.get(event.feed_id):
            state.apply(event, as_of)
    rows = [
        states[feed_id].summary(feed, as_of, threshold)
        for feed_id, feed in sorted(feeds.items())
    ]
    timestamp = as_of.isoformat()
    payload = {
        "generated_at": timestamp,
        "size_swing_threshold_pct": threshold,
        "feeds": [dataclasses.asdict(row) for row in rows],
    }
    rawvault.storage.local.write_atomic(
        output / "status.json", (json.dumps(payload, indent=2) + "\n").encode()
    )
    rawvault.storage.local.write_atomic(
        output / "index.html", _html(rows, timestamp).encode()
    )
