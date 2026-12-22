"""Deterministic SQLite and file projections of the immutable ledger."""

import contextlib
import dataclasses
import json
import pathlib
import sqlite3
from typing import cast

import filelock

import rawvault.contracts as contracts
import rawvault.ledger as ledger
import rawvault.polling as polling
import rawvault.storage.base as base
import rawvault.storage.local as local

_TABLES: tuple[tuple[str, str], ...] = (
    ("schema_migrations", "version INTEGER PRIMARY KEY"),
    ("applied_ledger_keys", "key TEXT PRIMARY KEY, sha256 TEXT NOT NULL"),
    ("blobs", "sha256 TEXT PRIMARY KEY, size INTEGER NOT NULL"),
    (
        "runs",
        "feed_id TEXT NOT NULL, run_id TEXT NOT NULL, started_at TEXT NOT NULL,"
        "finished_at TEXT NOT NULL, status TEXT NOT NULL, event_json TEXT NOT"
        " NULL, PRIMARY KEY (feed_id, run_id)",
    ),
    (
        "observations",
        "feed_id TEXT NOT NULL, run_id TEXT NOT NULL, ordinal INTEGER NOT NULL,"
        "resource_id TEXT NOT NULL, url TEXT NOT NULL, status TEXT NOT NULL,"
        "sha256 TEXT, size INTEGER, observed_at TEXT NOT NULL, payload TEXT NOT"
        " NULL, PRIMARY KEY (feed_id, run_id, ordinal)",
    ),
    (
        "feed_state",
        "feed_id TEXT NOT NULL, resource_id TEXT NOT NULL, last_etag TEXT,"
        "last_modified TEXT, last_upstream_version TEXT NOT NULL,"
        "last_sha256 TEXT, last_size INTEGER, median_bytes INTEGER,"
        "byte_history TEXT NOT NULL, validator_scope TEXT, last_url TEXT,"
        "last_checked_at TEXT, last_changed_at TEXT, last_full_fetch_at TEXT,"
        "last_success_at TEXT,"
        "PRIMARY KEY (feed_id, resource_id)",
    ),
    (
        "frontier",
        "feed_id TEXT NOT NULL, resource_id TEXT NOT NULL, url TEXT NOT NULL,"
        "retry_after TEXT, consecutive_failures INTEGER NOT NULL, cursor TEXT,"
        "consecutive_unchanged_polls INTEGER NOT NULL,"
        "current_probe_interval_hours INTEGER, next_probe_due_at TEXT,"
        "PRIMARY KEY (feed_id, resource_id)",
    ),
    (
        "feed_probe_state",
        "feed_id TEXT PRIMARY KEY, last_checked_at TEXT, last_success_at TEXT,"
        "last_changed_at TEXT, consecutive_unchanged_polls INTEGER NOT NULL,"
        "consecutive_failures INTEGER NOT NULL, current_probe_interval_hours"
        " INTEGER, next_probe_due_at TEXT, outcome TEXT",
    ),
)


@dataclasses.dataclass(frozen=True, slots=True)
class _Projection:
    snapshot: contracts.FeedStateSnapshot
    url: str
    cursor: str | None


def _json(value: object) -> bytes:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return (text + "\n").encode("utf-8")


def _advance(
    item: ledger.Observation, previous: _Projection | None, observed_at: str
) -> _Projection:
    old = (
        previous.snapshot
        if previous
        else contracts.FeedStateSnapshot(resource_id=item.resource_id)
    )
    current = old
    if item.status in {"archived", "verified", "unchanged"}:
        history = old.byte_history
        archiving = item.status == "archived"
        full_fetch = item.status in {"archived", "verified"}
        if (
            archiving
            and item.size is not None
            and contracts.EXPECTED_SIZE_DROP_TAG not in item.tags
        ):
            history = (*history[-8:], item.size)
        if not archiving and old.last_sha256 is None:
            raise base.IntegrityError("unchanged resource has no archived base")
        if not archiving and item.sha256 is not None:
            if (item.sha256, item.size) != (old.last_sha256, old.last_size):
                raise base.IntegrityError(
                    "unchanged resource identity conflicts"
                )
        current = dataclasses.replace(
            old,
            last_etag=item.etag if full_fetch else old.last_etag,
            last_modified=(
                item.last_modified if full_fetch else old.last_modified
            ),
            last_upstream_version=(
                item.upstream_version
                if full_fetch
                else old.last_upstream_version
            ),
            last_sha256=item.sha256 or old.last_sha256,
            last_size=item.size if archiving else old.last_size,
            byte_history=history,
            last_validator_scope=(
                item.validator_scope if full_fetch else old.last_validator_scope
            ),
            last_url=item.url if full_fetch else old.last_url,
            last_checked_at=observed_at,
            last_success_at=observed_at,
            last_changed_at=(
                observed_at
                if archiving and item.sha256 != old.last_sha256
                else old.last_changed_at
            ),
            last_full_fetch_at=(
                observed_at if full_fetch else old.last_full_fetch_at
            ),
        )
    if item.status != "deferred" or previous is None:
        current = dataclasses.replace(
            current,
            last_checked_at=(
                current.last_checked_at
                if item.status == "deferred"
                else observed_at
            ),
            retry_after=item.retry_after,
            consecutive_failures=item.consecutive_failures,
        )
    cursor = (
        item.cursor if item.cursor else (previous.cursor if previous else None)
    )
    return _Projection(current, item.url, cursor)


def _store_run(
    connection: sqlite3.Connection,
    event: ledger.RunEvent,
    checksum: str,
) -> None:
    connection.execute(
        "INSERT INTO applied_ledger_keys VALUES (?, ?)",
        (ledger.event_key(event), checksum),
    )
    connection.execute(
        "INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?)",
        (
            event.feed_id,
            event.run_id,
            event.started_at,
            event.finished_at,
            event.status,
            event.model_dump_json(),
        ),
    )


def _store_observation(
    connection: sqlite3.Connection,
    event: ledger.RunEvent,
    ordinal: int,
    item: ledger.Observation,
    sizes: dict[str, int],
) -> None:
    if item.status == "archived" and item.sha256 and item.size is not None:
        if item.sha256 not in sizes:
            sizes[item.sha256] = item.size
            connection.execute(
                "INSERT INTO blobs VALUES (?, ?)", (item.sha256, item.size)
            )
        elif sizes[item.sha256] != item.size:
            raise base.IntegrityError("blob byte counts disagree across runs")
    connection.execute(
        "INSERT INTO observations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            event.feed_id,
            event.run_id,
            ordinal,
            item.resource_id,
            item.url,
            item.status,
            item.sha256,
            item.size,
            event.finished_at,
            item.model_dump_json(),
        ),
    )


def _store_state(
    connection: sqlite3.Connection,
    projections: dict[tuple[str, str], _Projection],
    probes: dict[str, ledger.ProbeState],
) -> dict[str, dict[str, object]]:
    states: dict[str, dict[str, object]] = {}
    for (feed, resource), projection in sorted(projections.items()):
        state = projection.snapshot
        probe = probes[feed]
        connection.execute(
            "INSERT INTO feed_state VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
            " ?, ?, ?, ?, ?)",
            (
                feed,
                resource,
                state.last_etag,
                state.last_modified,
                state.last_upstream_version,
                state.last_sha256,
                state.last_size,
                state.median_bytes,
                json.dumps(state.byte_history),
                state.last_validator_scope,
                state.last_url,
                state.last_checked_at,
                state.last_changed_at,
                state.last_full_fetch_at,
                state.last_success_at,
            ),
        )
        connection.execute(
            "INSERT INTO frontier VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                feed,
                resource,
                projection.url,
                state.retry_after,
                state.consecutive_failures,
                projection.cursor,
                probe.consecutive_unchanged_polls,
                probe.current_probe_interval_hours,
                probe.next_probe_due_at,
            ),
        )
        states.setdefault(feed, {})[resource] = {
            **dataclasses.asdict(state),
            "median_bytes": state.median_bytes,
            "url": projection.url,
            "cursor": projection.cursor,
        }
    return states


def _store_probes(
    connection: sqlite3.Connection, probes: dict[str, ledger.ProbeState]
) -> None:
    connection.executemany(
        "INSERT INTO feed_probe_state VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            (
                feed_id,
                state.last_checked_at,
                state.last_success_at,
                state.last_changed_at,
                state.consecutive_unchanged_polls,
                state.consecutive_failures,
                state.current_probe_interval_hours,
                state.next_probe_due_at,
                state.outcome,
            )
            for feed_id, state in sorted(probes.items())
        ),
    )


def _publish_projections(
    root: pathlib.Path,
    manifests: dict[str, list[bytes]],
    provenance: dict[tuple[str, str], dict[str, object]],
    states: dict[str, dict[str, object]],
    probes: dict[str, ledger.ProbeState],
) -> None:
    manifest_dir = root / "manifests"
    for feed, records in sorted(manifests.items()):
        local.write_atomic(manifest_dir / f"{feed}.jsonl", b"".join(records))
    for stale in manifest_dir.glob("*.jsonl"):
        if stale.stem not in manifests:
            stale.unlink()
    local.write_atomic(root / "state" / "feed_state.json", _json(states))
    local.write_atomic(
        root / "state" / "probe_state.json",
        _json(
            {
                feed: state.model_dump(mode="json")
                for feed, state in probes.items()
            }
        ),
    )
    index = {"resources": [provenance[key] for key in sorted(provenance)]}
    local.write_atomic(root / "index" / "catalog_index.json", _json(index))


def rebuild(root: pathlib.Path) -> dict[str, int]:
    """Replay events into the WAL catalog and refresh derived views."""
    root.mkdir(parents=True, exist_ok=True)
    lock = root / "staging" / "locks" / "catalog.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    with filelock.FileLock(lock, timeout=60):
        return _rebuild(root)


def _rebuild(root: pathlib.Path) -> dict[str, int]:
    events = [
        (ledger.read(path, path.relative_to(root).as_posix()), path)
        for path in sorted((root / "ledger").rglob("*.json"))
    ]
    events.sort(key=lambda pair: ledger.sort_key(pair[0]))
    projections: dict[tuple[str, str], _Projection] = {}
    probes: dict[str, ledger.ProbeState] = {}
    provenance: dict[tuple[str, str], dict[str, object]] = {}
    manifests: dict[str, list[bytes]] = {}
    sizes: dict[str, int] = {}
    count = 0
    with contextlib.closing(sqlite3.connect(root / "catalog.db")) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = FULL")
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            for table, schema in _TABLES:
                conn.execute(f"DROP TABLE IF EXISTS {table}")
                conn.execute(f"CREATE TABLE {table} ({schema})")
            conn.execute(
                "INSERT INTO schema_migrations VALUES (1), (2), (3), (4), (5)"
            )
            for event, path in events:
                _store_run(conn, event, base.hash_file(path)[0])
                probes[event.feed_id] = polling.replay(
                    probes.get(event.feed_id) or ledger.ProbeState(), event
                )
                for ordinal, item in enumerate(event.observations):
                    _store_observation(conn, event, ordinal, item, sizes)
                    key = event.feed_id, item.resource_id
                    projections[key] = _advance(
                        item, projections.get(key), event.finished_at
                    )
                    _record_provenance(event, item, key, provenance, manifests)
                    count += 1
            states = _store_state(conn, projections, probes)
            _store_probes(conn, probes)
        _publish_projections(root, manifests, provenance, states, probes)
    return {
        "blobs": len(sizes),
        "runs": len(events),
        "observations": count,
        "feed_state": len(projections),
        "frontier": len(projections),
        "probe_state": len(probes),
    }


def _record_provenance(
    event: ledger.RunEvent,
    item: ledger.Observation,
    key: tuple[str, str],
    provenance: dict[tuple[str, str], dict[str, object]],
    manifests: dict[str, list[bytes]],
) -> None:
    record = {
        **item.model_dump(mode="json"),
        "feed_id": event.feed_id,
        "run_id": event.run_id,
        "observed_at": event.finished_at,
        "license": event.license,
        "freshness_sla_hours": event.freshness_sla_hours,
        "caveats": event.caveats,
        "pii_classification": event.pii_classification,
        "license_review_required": event.license_review_required,
    }
    manifests.setdefault(event.feed_id, []).append(_json(record))
    if item.status == "archived":
        provenance[key] = {**record, "archived_at": event.finished_at}
    elif item.status in {"verified", "unchanged"} and key in provenance:
        provenance[key]["observed_at"] = event.finished_at


def read_state(
    root: pathlib.Path, feed_id: str
) -> dict[str, contracts.FeedStateSnapshot]:
    """Read conditional validators, size history, and retry deadlines."""
    if not (root / "catalog.db").exists():
        return {}
    states = {}
    with contextlib.closing(sqlite3.connect(root / "catalog.db")) as conn:
        columns = {
            row[1] for row in conn.execute("PRAGMA table_info(feed_state)")
        }
        extras = ", ".join(
            column if column in columns else "NULL"
            for column in (
                "validator_scope",
                "last_url",
                "last_checked_at",
                "last_changed_at",
                "last_full_fetch_at",
                "last_success_at",
            )
        )
        query = (
            "SELECT s.resource_id, last_etag, last_modified,"
            "last_upstream_version, last_sha256, last_size, byte_history,"
            f"retry_after, consecutive_failures, {extras}"
            " FROM feed_state s JOIN frontier f USING (feed_id, resource_id)"
            " WHERE s.feed_id = ? ORDER BY s.resource_id"
        )
        for row in conn.execute(query, (feed_id,)):
            states[row[0]] = contracts.FeedStateSnapshot(
                resource_id=row[0],
                last_etag=row[1],
                last_modified=row[2],
                last_upstream_version=row[3],
                last_sha256=row[4],
                last_size=row[5],
                byte_history=tuple(cast(list[int], json.loads(row[6]))),
                retry_after=row[7],
                consecutive_failures=row[8],
                last_validator_scope=row[9],
                last_url=row[10],
                last_checked_at=row[11],
                last_changed_at=row[12],
                last_full_fetch_at=row[13],
                last_success_at=row[14],
            )
    return states


def read_probe_states(root: pathlib.Path) -> dict[str, ledger.ProbeState]:
    """Read replayed feed deadlines, including discovery-only failures."""
    if not (root / "catalog.db").is_file():
        return {}
    with contextlib.closing(sqlite3.connect(root / "catalog.db")) as conn:
        if not conn.execute("PRAGMA table_info(feed_probe_state)").fetchone():
            return {}
        conn.row_factory = sqlite3.Row
        states = {}
        for row in conn.execute(
            "SELECT * FROM feed_probe_state ORDER BY feed_id"
        ):
            payload = dict(row)
            feed_id = payload.pop("feed_id")
            states[feed_id] = ledger.ProbeState.model_validate(payload)
        return states


def freshness(root: pathlib.Path) -> list[dict[str, str | None]]:
    """List each resource's latest durable check, change, and full fetch."""
    fields = (
        "feed_id",
        "resource_id",
        "last_checked_at",
        "last_changed_at",
        "last_full_fetch_at",
        "last_success_at",
    )
    with contextlib.closing(sqlite3.connect(root / "catalog.db")) as conn:
        rows = conn.execute(
            f"SELECT {', '.join(fields)} FROM feed_state"
            " ORDER BY feed_id, resource_id"
        )
        return [dict(zip(fields, row, strict=True)) for row in rows]


def blobs(root: pathlib.Path) -> tuple[tuple[str, int], ...]:
    """List all expected archive blob identities in stable order."""
    if not (root / "catalog.db").exists():
        return ()
    with contextlib.closing(sqlite3.connect(root / "catalog.db")) as conn:
        rows = conn.execute("SELECT sha256, size FROM blobs ORDER BY sha256")
        return tuple((row[0], row[1]) for row in rows)
