"""Immutable, integrity-checked archive events."""

import datetime
import hashlib
import pathlib
import re
import tempfile
from typing import Literal, cast

import pydantic

import rawvault.storage.base as base
import rawvault.storage.local as local

type ObservationStatus = Literal[
    "archived", "verified", "unchanged", "failed", "deferred", "quarantined"
]
type RunStatus = Literal["ok", "partial", "failed"]
type ProbeOutcome = Literal[
    "changed", "unchanged", "probe_failure", "quarantined", "deferred"
]


class Observation(pydantic.BaseModel):
    """Result and resumable state for one logical upstream resource."""

    model_config = pydantic.ConfigDict(strict=True, frozen=True, extra="forbid")

    resource_id: str = pydantic.Field(min_length=1, max_length=1024)
    url: str
    status: ObservationStatus
    sha256: str | None = pydantic.Field(default=None, pattern=r"^[a-f0-9]{64}$")
    size: int | None = pydantic.Field(default=None, ge=0)
    etag: str | None = None
    last_modified: str | None = None
    upstream_version: str = ""
    retry_after: str | None = None
    consecutive_failures: int = pydantic.Field(default=0, ge=0)
    tags: tuple[str, ...] = ()
    error: str | None = None
    source_url: str | None = None
    cursor: str | None = None
    validator_scope: str | None = pydantic.Field(
        default=None, pattern=r"^[a-f0-9]{64}$"
    )

    @pydantic.model_serializer(mode="wrap")
    def serialize(
        self, handler: pydantic.SerializerFunctionWrapHandler
    ) -> dict[str, object]:
        """Preserve canonical v1 bytes for events without scoped validators."""
        payload = cast(dict[str, object], handler(self))
        if self.validator_scope is None:
            payload.pop("validator_scope", None)
        return payload

    @pydantic.model_validator(mode="after")
    def check_blob_identity(self) -> "Observation":
        """Require both a checksum and byte count for archived content."""
        if (self.sha256 is None) != (self.size is None):
            raise ValueError("incomplete observation blob identity")
        if self.status in {"archived", "verified"} and self.sha256 is None:
            raise ValueError("full fetch observation requires a blob")
        if self.retry_after is not None:
            parse_time(self.retry_after)
        return self


class ProbeState(pydantic.BaseModel):
    """Persist the feed-level probe frontier independently of payloads."""

    model_config = pydantic.ConfigDict(strict=True, frozen=True, extra="forbid")

    last_checked_at: str | None = None
    last_success_at: str | None = None
    last_changed_at: str | None = None
    consecutive_unchanged_polls: int = pydantic.Field(default=0, ge=0)
    consecutive_failures: int = pydantic.Field(default=0, ge=0)
    current_probe_interval_hours: int | None = pydantic.Field(
        default=None, gt=0
    )
    next_probe_due_at: str | None = None
    outcome: ProbeOutcome | None = None

    @pydantic.model_validator(mode="after")
    def check_times(self) -> "ProbeState":
        """Require aware timestamps and a due time after its check."""
        for stamp in (self.last_success_at, self.last_changed_at):
            if stamp is not None:
                parse_time(stamp)
        checked = (
            parse_time(self.last_checked_at) if self.last_checked_at else None
        )
        if self.next_probe_due_at is not None and (
            checked is None or parse_time(self.next_probe_due_at) <= checked
        ):
            raise ValueError("probe deadline must follow a completed check")
        return self


class RunEvent(pydantic.BaseModel):
    """Append-only result of an isolated feed attempt."""

    model_config = pydantic.ConfigDict(strict=True, frozen=True, extra="forbid")

    feed_id: str = pydantic.Field(pattern=r"^[a-z][a-z0-9_]{1,48}$")
    run_id: str = pydantic.Field(pattern=r"^[a-zA-Z0-9-]{1,80}$")
    started_at: str
    finished_at: str
    status: RunStatus
    observations: tuple[Observation, ...] = ()
    error: str | None = None
    license: str = ""
    freshness_sla_hours: int = pydantic.Field(default=24, ge=1)
    caveats: tuple[str, ...] = ()
    pii_classification: str = ""
    license_review_required: bool = False
    workflow_run_url: str | None = None
    probe_state: ProbeState | None = None
    full_probe: bool = True

    @pydantic.model_serializer(mode="wrap")
    def serialize(
        self, handler: pydantic.SerializerFunctionWrapHandler
    ) -> dict[str, object]:
        """Keep pre-checkpoint ledger records byte-for-byte replayable."""
        payload = cast(dict[str, object], handler(self))
        if self.workflow_run_url is None:
            payload.pop("workflow_run_url", None)
        if self.probe_state is None:
            payload.pop("probe_state", None)
        if self.full_probe:
            payload.pop("full_probe", None)
        return payload

    @pydantic.model_validator(mode="after")
    def check_times(self) -> "RunEvent":
        """Require timezone-aware times and a nonnegative duration."""
        if parse_time(self.finished_at) < parse_time(self.started_at):
            raise ValueError("run finish precedes its start")
        if self.probe_state is not None and (
            not self.full_probe
            or self.probe_state.last_checked_at != self.finished_at
        ):
            raise ValueError("probe checkpoint does not match the run")
        return self


class _Record(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(strict=True, frozen=True, extra="forbid")

    version: Literal[1] = 1
    sha256: str
    event: RunEvent


def parse_time(value: str) -> datetime.datetime:
    """Normalize an aware ledger timestamp to UTC."""
    converted = datetime.datetime.fromisoformat(value)
    if converted.tzinfo is None:
        raise ValueError("ledger timestamps require a timezone")
    return converted.astimezone(datetime.UTC)


def sort_key(event: RunEvent) -> tuple[datetime.datetime, str, str]:
    """Return a finish-time ordering with a stable concurrent tie-breaker."""
    return parse_time(event.finished_at), event.feed_id, event.run_id


def event_key(event: RunEvent) -> str:
    """Compute the only valid publish path for an event."""
    start = parse_time(event.started_at)
    prefix = f"ledger/year={start:%Y}/month={start:%m}/day={start:%d}"
    return f"{prefix}/{event.feed_id}__{event.run_id}.json"


def validate_key(key: str) -> None:
    """Reject unsafe or foreign keys before reading archive events."""
    pattern = (
        r"ledger/year=[0-9]{4}/month=[0-9]{2}/day=[0-9]{2}/"
        r"[a-z][a-z0-9_]{1,48}__[a-zA-Z0-9-]{1,80}\.json"
    )
    if re.fullmatch(pattern, key) is None:
        raise base.IntegrityError("invalid ledger key")


def _encode(event: RunEvent) -> bytes:
    digest = hashlib.sha256(event.model_dump_json().encode()).hexdigest()
    return (
        _Record(sha256=digest, event=event).model_dump_json() + "\n"
    ).encode()


def read(path: pathlib.Path, key: str) -> RunEvent:
    """Verify an event's canonical bytes and agreement with its key."""
    return decode(path.read_bytes(), key)


def decode(raw: bytes, key: str) -> RunEvent:
    """Validate an exact ledger envelope supplied by a storage backend."""
    validate_key(key)
    try:
        event = _Record.model_validate_json(raw).event
    except pydantic.ValidationError:
        raise base.IntegrityError(f"invalid ledger event {key}") from None
    if raw != _encode(event) or event_key(event) != key:
        raise base.IntegrityError(f"ledger integrity check failed for {key}")
    return event


def append(root: pathlib.Path, event: RunEvent) -> pathlib.Path:
    """Publish an event once and accept byte-identical retries."""
    key = event_key(event)
    path = root / key
    staging = root / "staging"
    staging.mkdir(parents=True, exist_ok=True)
    payload = _encode(event)
    digest = hashlib.sha256(payload).hexdigest()
    lock = staging / "locks" / f"{event.feed_id}__{event.run_id}.lock"
    with tempfile.TemporaryDirectory(dir=staging) as directory:
        candidate = pathlib.Path(directory) / "event.json"
        candidate.write_bytes(payload)
        local.publish_file(candidate, path, digest, len(payload), lock)
    return path
