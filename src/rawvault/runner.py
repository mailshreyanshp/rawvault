"""Isolate workers and commit validated archive observations."""

import contextlib
import datetime
import os
import pathlib
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Mapping

import filelock
import pydantic

import rawvault.alerts
import rawvault.catalog
import rawvault.config
import rawvault.contracts
import rawvault.ledger
import rawvault.polling
import rawvault.storage.base
import rawvault.storage.local
import rawvault.storage.replication
import rawvault.storage.s3_compat
import rawvault.worker

_RUNTIME_ENV = frozenset({"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR"})
_DENIED_PREFIXES = (
    "VAULT_",
    "RAWVAULT_",
    "AWS_",
    "S3_",
    "R2_",
    "B2_",
    "CLOUDFLARE_",
    *rawvault.alerts.ALERT_ENV_PREFIXES,
    "GITHUB_",
    "GH_",
    "ACTIONS_",
    "PYTHON",
    "PIP_",
    "UV_",
    "LD_",
    "DYLD_",
)


class NotDueError(ValueError):
    """Indicate that another completed probe moved the deadline."""


def worker_environment(
    source: Mapping[str, str],
    feed: rawvault.config.FeedConfig,
    staging: pathlib.Path,
) -> dict[str, str]:
    """Build an explicit allowlist with infrastructure variables denied."""
    declared = set(feed.required_env_vars) | set(feed.optional_env_vars)
    env = {
        name: value
        for name, value in source.items()
        if name.upper() in _RUNTIME_ENV
        or (name in declared and not name.upper().startswith(_DENIED_PREFIXES))
    }
    env["RAWVAULT_STAGING_DIR"] = str(staging.resolve())
    return env


def _worker(
    root: pathlib.Path,
    settings: rawvault.config.Settings,
    feed: rawvault.config.FeedConfig,
    staging: pathlib.Path,
    request: rawvault.worker.Request,
) -> rawvault.worker.Outcome:
    (staging / "request.json").write_text(
        request.model_dump_json(), encoding="utf-8"
    )
    env = worker_environment(os.environ, feed, staging)
    timeout = settings.worker_timeout
    if not request.audit and feed.worker_timeout is not None:
        timeout = feed.worker_timeout
    try:
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-m",
                "rawvault.worker",
                "--feed",
                feed.feed_id,
                "--root",
                str(root.resolve()),
            ],
            cwd=staging,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return rawvault.worker.Outcome(error="worker exceeded wall-clock limit")
    except OSError:
        return rawvault.worker.Outcome(error="worker could not be launched")
    if result.returncode != 0:
        return rawvault.worker.Outcome(
            error=f"worker exited {result.returncode}"
        )
    try:
        with (staging / "outcome.json").open("rb") as stream:
            contents = stream.read(settings.max_metadata_bytes + 1)
        if len(contents) > settings.max_metadata_bytes:
            return rawvault.worker.Outcome(
                error="worker result exceeded byte cap"
            )
        return rawvault.worker.Outcome.model_validate_json(contents)
    except (OSError, pydantic.ValidationError):
        return rawvault.worker.Outcome(error="worker result missing or invalid")


def _staging(vault: pathlib.Path) -> pathlib.Path:
    staging = vault / "staging"
    staging.mkdir(parents=True, exist_ok=True)
    return staging


def audit(
    root: pathlib.Path,
    vault: pathlib.Path,
    settings: rawvault.config.Settings,
    feed: rawvault.config.FeedConfig,
    profile: str | None,
) -> rawvault.worker.Outcome:
    """Probe feed discovery under the same network policy as ingestion."""
    with tempfile.TemporaryDirectory(dir=_staging(vault)) as staging:
        return _worker(
            root,
            settings,
            feed,
            pathlib.Path(staging),
            rawvault.worker.Request(audit=True, profile=profile),
        )


def cloud_backend(
    settings: rawvault.config.Settings,
) -> rawvault.storage.s3_compat.S3CompatBackend | None:
    """Read cloud credentials in the controller only when cloud is selected."""
    mode = os.environ.get("VAULT_STORAGE_MODE") or settings.storage_mode
    if mode == "s3_compat":
        return rawvault.storage.s3_compat.from_env()
    if mode != "local":
        raise ValueError("VAULT_STORAGE_MODE must be local or s3_compat")
    return None


def _commit_observations(
    outcome: rawvault.worker.Outcome,
    staging: pathlib.Path,
    backend: rawvault.storage.base.StorageBackend,
) -> tuple[rawvault.ledger.Observation, ...]:
    committed = []
    for index, observation in enumerate(outcome.observations):
        digest = observation.sha256
        size = observation.size
        if observation.status in {"archived", "verified"}:
            if digest is None or size is None:
                raise ValueError("successful worker result lacks blob identity")
            key = rawvault.storage.base.blob_key(digest)
            if observation.status == "archived":
                path = staging / f"{index}.part"
                if not path.is_file() or path.is_symlink():
                    raise ValueError(
                        "staged blob missing or not a regular file"
                    )
                backend.put_file(path, digest, size)
            if not backend.verify(key, digest, size):
                raise ValueError("archive object failed identity verification")
        committed.append(observation)
    return tuple(committed)


def _ledger_observations(
    event: rawvault.ledger.RunEvent,
    state: Mapping[str, rawvault.contracts.FeedStateSnapshot],
) -> tuple[rawvault.ledger.Observation, ...]:
    day = (
        datetime.datetime.fromisoformat(event.finished_at)
        .astimezone(datetime.UTC)
        .date()
    )
    saved = []
    for item in event.observations:
        previous = state.get(item.resource_id)
        if (
            item.status == "unchanged"
            and previous
            and previous.last_checked_at
            and not previous.consecutive_failures
            and previous.retry_after is None
            and datetime.datetime.fromisoformat(previous.last_checked_at)
            .astimezone(datetime.UTC)
            .date()
            == day
        ):
            continue
        saved.append(item)
    return tuple(saved)


def _run_status(
    observations: tuple[rawvault.ledger.Observation, ...],
    error: str | None,
) -> rawvault.ledger.RunStatus:
    if error:
        return "failed"
    failures = sum(
        item.status in {"quarantined", "failed"} for item in observations
    )
    if failures:
        return "failed" if failures == len(observations) else "partial"
    return "ok"


def run(
    root: pathlib.Path,
    vault: pathlib.Path,
    settings: rawvault.config.Settings,
    feed: rawvault.config.FeedConfig,
    request: rawvault.worker.Request,
    *,
    due_only: bool = False,
) -> rawvault.ledger.RunEvent:
    """Publish one feed's immutable event after verifying its blobs."""
    staging_dir = _staging(vault)
    if shutil.disk_usage(staging_dir).free < settings.min_free_bytes:
        raise OSError("insufficient disk space for a new staging run")
    lock = filelock.FileLock(vault / f".{feed.feed_id}.lock", timeout=0)
    with lock, tempfile.TemporaryDirectory(dir=staging_dir) as staging_name:
        run_id = uuid.uuid4().hex
        staging = pathlib.Path(staging_name)
        cloud = cloud_backend(settings)
        if cloud is not None:
            rawvault.storage.s3_compat.fetch_ledger(cloud, vault)
        rawvault.catalog.rebuild(vault)
        previous = (
            rawvault.catalog.read_probe_states(vault).get(feed.feed_id)
            or rawvault.ledger.ProbeState()
        )
        started = datetime.datetime.now(datetime.UTC)
        due = rawvault.polling.deadline(feed, previous)
        if due_only and due is not None and due > started:
            raise NotDueError("Feed is no longer due")
        state = rawvault.catalog.read_state(vault, feed.feed_id)
        request = request.model_copy(update={"state": tuple(state.values())})
        rawvault.alerts.ping(feed.feed_id, "start")
        try:
            outcome = _worker(root, settings, feed, staging, request)
            backend: rawvault.storage.base.StorageBackend = (
                cloud
                if cloud is not None
                else rawvault.storage.local.LocalCASBackend(vault)
            )
            observations = _commit_observations(outcome, staging, backend)
            event = rawvault.ledger.RunEvent(
                feed_id=feed.feed_id,
                run_id=run_id,
                started_at=started.isoformat(),
                finished_at=datetime.datetime.now(datetime.UTC).isoformat(),
                status=_run_status(observations, outcome.error),
                observations=observations,
                license=feed.license,
                freshness_sla_hours=feed.change_warn_hours,
                caveats=feed.caveats,
                pii_classification=feed.pii_classification or "",
                license_review_required=feed.license_review_required,
                error=outcome.error,
                workflow_run_url=rawvault.alerts.current_actions_url(),
                full_probe=request.only_resource is None
                and request.profile is None,
            )
            if event.full_probe:
                revision_changed = any(
                    item.status == "verified"
                    and (old := state.get(item.resource_id)) is not None
                    and (
                        item.url != old.last_url
                        or bool(item.upstream_version)
                        and item.upstream_version != old.last_upstream_version
                    )
                    for item in observations
                )
                checkpoint = rawvault.polling.advance(
                    feed,
                    event,
                    previous,
                    discovery_retry_at=outcome.retry_after,
                    revision_changed=revision_changed,
                )
                event = event.model_copy(update={"probe_state": checkpoint})
            saved = _ledger_observations(event, state)
            published = event.full_probe or bool(saved) or event.status != "ok"
            if published:
                durable = event.model_copy(update={"observations": saved})
                if cloud is not None:
                    pending = staging / "publication"
                    path = rawvault.ledger.append(pending, durable)
                    rawvault.storage.s3_compat.upload_ledger(
                        cloud, pending, path
                    )
                rawvault.ledger.append(vault, durable)
                rawvault.catalog.rebuild(vault)
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
            ping_ok = rawvault.alerts.ping(
                feed.feed_id,
                "fail",
                f"Controller error: {type(error).__name__}",
            )
            with contextlib.suppress(OSError):
                rawvault.alerts.report(
                    vault,
                    run_id,
                    {
                        "feed_id": feed.feed_id,
                        "run_id": run_id,
                        "status": "failed",
                        "error": type(error).__name__,
                        "healthcheck_ok": ping_ok,
                    },
                )
            raise
        failed = sum(item.status == "failed" for item in observations)
        quarantined = sum(item.status == "quarantined" for item in observations)
        diagnostic = (
            outcome.error or f"Failed: {failed}; quarantined: {quarantined}"
        )
        ping_ok = rawvault.alerts.ping(
            feed.feed_id,
            "success" if event.status == "ok" else "fail",
            diagnostic,
        )
        rawvault.alerts.report(
            vault,
            run_id,
            {
                "feed_id": feed.feed_id,
                "run_id": run_id,
                "status": event.status,
                "checked_at": event.finished_at,
                "resources": len(observations),
                "ledger_written": published,
                "probe_state": (
                    event.probe_state.model_dump(mode="json")
                    if event.probe_state is not None
                    else None
                ),
                "error": outcome.error,
                "healthcheck_ok": ping_ok,
            },
        )
        return event
