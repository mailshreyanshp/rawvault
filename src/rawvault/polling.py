"""Advance and replay adaptive probe state independently of archive bytes."""

import datetime
import math

import rawvault.config
import rawvault.ledger

_URGENT = frozenset({"probe_failure", "quarantined"})


def _outcome(event: rawvault.ledger.RunEvent) -> rawvault.ledger.ProbeOutcome:
    statuses = {item.status for item in event.observations}
    if "quarantined" in statuses:
        return "quarantined"
    if event.status != "ok":
        return "probe_failure"
    if "archived" in statuses:
        return "changed"
    return "deferred" if "deferred" in statuses else "unchanged"


def _grow(feed: rawvault.config.FeedConfig, hours: int) -> int:
    ceiling = feed.max_probe_interval_hours
    if feed.probe_backoff_factor >= ceiling / hours:
        return ceiling
    return math.ceil(hours * feed.probe_backoff_factor)


def advance(
    feed: rawvault.config.FeedConfig,
    event: rawvault.ledger.RunEvent,
    previous: rawvault.ledger.ProbeState,
    *,
    discovery_retry_at: str | None = None,
    revision_changed: bool = False,
) -> rawvault.ledger.ProbeState:
    """Calculate a bounded next interval using the unfiltered probe result."""
    result = _outcome(event)
    changed = any(item.status == "archived" for item in event.observations)
    if revision_changed and result == "unchanged":
        result = "changed"
    complete = event.status == "ok" and all(
        item.status != "deferred" for item in event.observations
    )
    floor = feed.min_probe_interval_hours
    interval = max(floor, previous.current_probe_interval_hours or floor)
    if changed or revision_changed:
        interval = floor
    elif result == "unchanged" or (
        result in _URGENT and previous.consecutive_failures
    ):
        interval = _grow(feed, interval)
    elif result in _URGENT:
        interval = floor
    interval = min(interval, feed.max_probe_interval_hours)
    at = rawvault.ledger.parse_time(event.finished_at)
    due = at + datetime.timedelta(hours=interval)
    deadlines = [item.retry_after for item in event.observations]
    deadlines.append(discovery_retry_at)
    for retry in deadlines:
        if retry is not None:
            due = max(due, rawvault.ledger.parse_time(retry))
    unchanged = 0
    if result == "unchanged":
        unchanged = previous.consecutive_unchanged_polls + 1
    elif result == "deferred":
        unchanged = previous.consecutive_unchanged_polls
    return rawvault.ledger.ProbeState(
        last_checked_at=event.finished_at,
        last_success_at=event.finished_at
        if complete
        else previous.last_success_at,
        last_changed_at=event.finished_at
        if changed
        else previous.last_changed_at,
        consecutive_unchanged_polls=unchanged,
        consecutive_failures=0
        if complete
        else (previous.consecutive_failures + int(result in _URGENT)),
        current_probe_interval_hours=interval,
        next_probe_due_at=due.isoformat(),
        outcome=result,
    )


def _latest(*values: str | None) -> str | None:
    return max(
        (value for value in values if value is not None),
        key=rawvault.ledger.parse_time,
        default=None,
    )


def replay(
    previous: rawvault.ledger.ProbeState, event: rawvault.ledger.RunEvent
) -> rawvault.ledger.ProbeState:
    """Restore checkpoints without inferring new intervals for old records."""
    if event.probe_state is not None:
        return event.probe_state.model_copy(
            update={
                "last_success_at": _latest(
                    previous.last_success_at, event.probe_state.last_success_at
                ),
                "last_changed_at": _latest(
                    previous.last_changed_at, event.probe_state.last_changed_at
                ),
            }
        )
    result = _outcome(event)
    changed_at = (
        event.finished_at
        if any(item.status == "archived" for item in event.observations)
        else previous.last_changed_at
    )
    if not event.full_probe:
        return previous.model_copy(update={"last_changed_at": changed_at})
    return rawvault.ledger.ProbeState(
        last_checked_at=event.finished_at,
        last_success_at=(
            event.finished_at
            if event.status == "ok"
            and any(
                item.status in {"archived", "verified", "unchanged"}
                for item in event.observations
            )
            else previous.last_success_at
        ),
        last_changed_at=changed_at,
        consecutive_failures=(
            previous.consecutive_failures + 1 if result in _URGENT else 0
        ),
        outcome=result,
    )


def deadline(
    feed: rawvault.config.FeedConfig, state: rawvault.ledger.ProbeState
) -> datetime.datetime | None:
    """Return the persisted deadline or the floor for legacy check records."""
    if state.next_probe_due_at is not None:
        return rawvault.ledger.parse_time(state.next_probe_due_at)
    if state.last_checked_at is not None:
        return rawvault.ledger.parse_time(
            state.last_checked_at
        ) + datetime.timedelta(hours=feed.min_probe_interval_hours)
    return None


def change_warning(
    feed: rawvault.config.FeedConfig,
    last_changed_at: str | None,
    now: datetime.datetime,
) -> bool:
    """Flag an old content change for display without affecting probe health."""
    return last_changed_at is not None and (
        now - rawvault.ledger.parse_time(last_changed_at)
        > datetime.timedelta(hours=feed.change_warn_hours)
    )
