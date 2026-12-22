"""Operate a local or S3-compatible rawvault archive."""

import datetime
import json
import os
import pathlib
import shutil
import tempfile
import uuid
from typing import Annotated, cast

import filelock
import typer

import rawvault.alerts
import rawvault.catalog
import rawvault.config
import rawvault.dashboard
import rawvault.ledger
import rawvault.license_snapshots
import rawvault.net
import rawvault.polling
import rawvault.registry
import rawvault.runner
import rawvault.scaffold
import rawvault.storage.base
import rawvault.storage.local
import rawvault.storage.provenance
import rawvault.storage.replication
import rawvault.storage.s3_compat
import rawvault.timestamps
import rawvault.worker

app = typer.Typer(no_args_is_help=True, pretty_exceptions_show_locals=False)


def _json(payload: object) -> None:
    typer.echo(json.dumps(payload, sort_keys=True, ensure_ascii=True))


def _root(ctx: typer.Context) -> pathlib.Path:
    return pathlib.Path(ctx.obj)


def _settings(
    ctx: typer.Context,
) -> tuple[pathlib.Path, pathlib.Path, rawvault.config.Settings]:
    root = _root(ctx)
    settings = rawvault.config.load_settings(root)
    return root, root / settings.data_dir, settings


@app.callback()
def configure(
    ctx: typer.Context,
    root: Annotated[
        pathlib.Path, typer.Option(help="Project root.")
    ] = pathlib.Path("."),
) -> None:
    """Archive and verify public upstreams using the project config."""
    ctx.obj = root.resolve()


@app.command()
def doctor(ctx: typer.Context) -> None:
    """Check configuration, storage mode, and free disk space."""
    root, vault, settings = _settings(ctx)
    feeds = rawvault.registry.discover(root)
    free = shutil.disk_usage(root).free
    _json(
        {
            "feed_count": len(feeds),
            "free_bytes": free,
            "free_disk_floor": settings.min_free_bytes,
            "storage_mode": os.environ.get("VAULT_STORAGE_MODE")
            or settings.storage_mode,
            "vault": str(vault),
        }
    )
    if free < settings.min_free_bytes:
        raise typer.Exit(1)


@app.command("validate-feeds")
def validate_feeds(ctx: typer.Context) -> None:
    """Verify all adapter and configuration pairs before scheduling."""
    root, _, _ = _settings(ctx)
    feeds = rawvault.registry.discover(root)
    for feed_id in feeds:
        rawvault.registry.load(root, feed_id)
    typer.echo(f"Validated {len(feeds)} feed(s).")


@app.command("list-feeds")
def list_feeds(
    ctx: typer.Context,
    format: Annotated[str, typer.Option()] = "text",
    enabled_only: Annotated[bool, typer.Option()] = False,
) -> None:
    """List discovered feeds or emit a JSON array for workflow matrices."""
    feeds = rawvault.registry.discover(_root(ctx))
    rows = [
        {
            "feed_id": feed.feed_id,
            "tier": feed.tier,
            "tags": feed.tags,
            "profiles": feed.profiles,
            "credential_env_vars": feed.required_env_vars
            + feed.optional_env_vars,
            "pattern": feed.pattern,
            "enabled": feed.is_enabled(os.environ),
            "license_review_required": feed.license_review_required,
            "min_probe_interval_hours": feed.min_probe_interval_hours,
            "max_probe_interval_hours": feed.max_probe_interval_hours,
            "probe_backoff_factor": feed.probe_backoff_factor,
            "backstop_full_fetch_hours": feed.backstop_full_fetch_hours,
            "change_warn_hours": feed.change_warn_hours,
        }
        for feed in feeds.values()
        if (not enabled_only or feed.is_enabled(os.environ))
    ]
    if format == "json":
        _json(rows)
    elif format == "text":
        for row in rows:
            tags = ",".join(cast(tuple[str, ...], row["tags"]))
            columns = f"{row['feed_id']}\t{row['pattern']}\t{row['tier']}"
            typer.echo(f"{columns}\t{tags}" if tags else columns)
    else:
        raise typer.BadParameter("format must be text or json")


def _replay_catalog(
    vault: pathlib.Path, settings: rawvault.config.Settings
) -> dict[str, int]:
    cloud = rawvault.runner.cloud_backend(settings)
    if cloud is not None:
        rawvault.storage.s3_compat.fetch_ledger(cloud, vault)
    return rawvault.catalog.rebuild(vault)


def _probe_row(
    feed: rawvault.config.FeedConfig,
    state: rawvault.ledger.ProbeState,
    now: datetime.datetime,
) -> dict[str, object]:
    due_at = rawvault.polling.deadline(feed, state)
    return {
        **state.model_dump(mode="json"),
        "feed_id": feed.feed_id,
        "enabled": feed.is_enabled(os.environ),
        "license_review_required": feed.license_review_required,
        "credential_env_vars": feed.required_env_vars + feed.optional_env_vars,
        "due": due_at is None or due_at <= now,
        "next_probe_due_at": due_at.isoformat() if due_at is not None else None,
        "change_warning": rawvault.polling.change_warning(
            feed, state.last_changed_at, now
        ),
        "change_warn_hours": feed.change_warn_hours,
    }


@app.command("due-feeds")
def due_feeds(
    ctx: typer.Context,
    now: Annotated[str | None, typer.Option()] = None,
    format: Annotated[str, typer.Option()] = "text",
    include_disabled: Annotated[bool, typer.Option()] = False,
) -> None:
    """List feeds whose persisted adaptive probe deadline has arrived."""
    if format not in {"json", "text"}:
        raise typer.BadParameter("format must be text or json")
    try:
        at = (
            rawvault.ledger.parse_time(now)
            if now
            else datetime.datetime.now(datetime.UTC)
        )
    except ValueError:
        raise typer.BadParameter(
            "now must be an ISO timestamp with timezone"
        ) from None
    root, vault, settings = _settings(ctx)
    feeds = rawvault.registry.discover(root)
    _replay_catalog(vault, settings)
    states = rawvault.catalog.read_probe_states(vault)
    rows = []
    for feed in feeds.values():
        if not include_disabled and (
            not feed.is_enabled(os.environ) or feed.license_review_required
        ):
            continue
        row = _probe_row(
            feed, states.get(feed.feed_id) or rawvault.ledger.ProbeState(), at
        )
        if row["due"]:
            rows.append(row)
    if format == "json":
        _json(rows)
    else:
        for row in rows:
            eligible = row["enabled"] and not row["license_review_required"]
            state = "due" if eligible else "excluded"
            deadline = row["next_probe_due_at"] or "never_checked"
            typer.echo(f"{row['feed_id']}\t{state}\t{deadline}")


@app.command("new-feed")
def new_feed(
    ctx: typer.Context,
    feed_id: str,
    pattern: Annotated[str, typer.Option()] = "direct_file",
) -> None:
    """Create an independent feed from one of the supported patterns."""
    if pattern not in {
        "direct_file",
        "directory_index",
        "multi_step_download",
        "paginated_api",
    }:
        raise typer.BadParameter("unsupported feed pattern")
    for path in rawvault.scaffold.new_feed(
        _root(ctx), feed_id, cast(rawvault.config.FeedPattern, pattern)
    ):
        typer.echo(path)


@app.command("check-connections")
def check_connections(
    ctx: typer.Context,
    feed: Annotated[str | None, typer.Option()] = None,
    format: Annotated[str, typer.Option()] = "text",
) -> None:
    """Probe discovery for each publisher profile and report HTTP evidence."""
    root, vault, settings = _settings(ctx)
    feeds = rawvault.registry.discover(root)
    if feed and feed not in feeds:
        raise typer.BadParameter("unknown feed ID")
    if format not in {"json", "text"}:
        raise typer.BadParameter("format must be text or json")
    rows = []
    failed = False
    for declaration in feeds.values():
        if feed is not None and declaration.feed_id != feed:
            continue
        if declaration.enabled_with_env and not declaration.is_enabled(
            os.environ
        ):
            if feed is not None:
                raise typer.BadParameter(
                    "feed requires a configured credential"
                )
            continue
        for profile in declaration.profiles or (None,):
            outcome = rawvault.runner.audit(
                root, vault, settings, declaration, profile
            )
            failed |= outcome.error is not None
            row = {
                "feed_id": declaration.feed_id,
                "profile": profile,
                "enabled": declaration.is_enabled(os.environ),
                "license_review_required": declaration.license_review_required,
                "discovery_url": outcome.discovery_url
                or rawvault.net.canonical_url(declaration.discovery_url),
                "http_status": outcome.http_status,
                "hosts": outcome.hosts,
                "discovered_resources": outcome.targets,
                "error": outcome.error,
            }
            rows.append(row)
            if format == "text":
                _json(row)
    if format == "json":
        _json(rows)
    if failed:
        raise typer.Exit(1)


@app.command()
def run(
    ctx: typer.Context,
    feed: Annotated[str | None, typer.Option()] = None,
    profile: Annotated[str | None, typer.Option()] = None,
    only_resource: Annotated[str | None, typer.Option()] = None,
    max_bytes: Annotated[int | None, typer.Option(min=1)] = None,
    force_accept_anomaly: Annotated[bool, typer.Option()] = False,
    force_full_fetch: Annotated[bool, typer.Option()] = False,
    due_only: Annotated[bool, typer.Option()] = False,
) -> None:
    """Ingest one feed or all enabled feeds with optional deadline checks."""
    root, vault, settings = _settings(ctx)
    feeds = rawvault.registry.discover(root)
    if feed and feed not in feeds:
        raise typer.BadParameter("unknown feed ID")
    if (only_resource or profile) and not feed:
        raise typer.BadParameter(
            "resource or profile selection requires a feed"
        )
    if (
        profile is not None
        and feed is not None
        and profile not in feeds[feed].profiles
    ):
        raise typer.BadParameter("unknown publisher resource profile")
    if due_only and (only_resource or profile):
        raise typer.BadParameter("due-only runs must probe the full feed")
    request = rawvault.worker.Request(
        profile=profile,
        only_resource=only_resource,
        max_bytes=max_bytes,
        force_accept_anomaly=force_accept_anomaly,
        force_full_fetch=force_full_fetch,
    )
    failed = False
    for declaration in feeds.values():
        selected = declaration.feed_id == feed or (
            feed is None
            and declaration.is_enabled(os.environ)
            and not declaration.license_review_required
        )
        if not selected:
            continue
        if declaration.enabled_with_env and not declaration.is_enabled(
            os.environ
        ):
            raise typer.BadParameter("feed requires a configured credential")
        if due_only and (
            not declaration.is_enabled(os.environ)
            or declaration.license_review_required
        ):
            raise typer.BadParameter("feed is excluded from automatic probes")
        try:
            event = rawvault.runner.run(
                root, vault, settings, declaration, request, due_only=due_only
            )
        except rawvault.runner.NotDueError:
            _json(
                {
                    "feed_id": declaration.feed_id,
                    "status": "not_due",
                    "ledger_written": False,
                    "observations": [],
                }
            )
            continue
        _json(
            {
                **event.model_dump(mode="json"),
                "ledger_written": (
                    vault / rawvault.ledger.event_key(event)
                ).is_file(),
            }
        )
        failed |= event.status != "ok"
    if failed:
        raise typer.Exit(1)


@app.command("rebuild-catalog")
def rebuild_catalog(ctx: typer.Context) -> None:
    """Rebuild all derived outputs from the immutable ledger."""
    _, vault, settings = _settings(ctx)
    _json(_replay_catalog(vault, settings))


@app.command("verify-vault")
def verify_vault(
    ctx: typer.Context,
    full_hash: Annotated[bool, typer.Option()] = False,
) -> None:
    """Verify every recorded blob against its immutable identity."""
    _, vault, settings = _settings(ctx)
    cloud = rawvault.runner.cloud_backend(settings)
    backend: rawvault.storage.base.StorageBackend = (
        cloud
        if cloud is not None
        else rawvault.storage.local.LocalCASBackend(vault)
    )
    if cloud is not None:
        rawvault.storage.s3_compat.fetch_ledger(cloud, vault)
    rawvault.catalog.rebuild(vault)
    known = rawvault.catalog.blobs(vault)
    failed = [
        sha
        for sha, size in known
        if not backend.verify(
            rawvault.storage.base.blob_key(sha), sha, size, full_hash=full_hash
        )
    ]
    _json({"checked": len(known), "failed": failed, "full_hash": full_hash})
    if failed:
        raise typer.Exit(1)


@app.command()
def status(ctx: typer.Context) -> None:
    """Show record counts and archive metadata for the local ledger."""
    root, vault, settings = _settings(ctx)
    counts = _replay_catalog(vault, settings)
    states = rawvault.catalog.read_probe_states(vault)
    now = datetime.datetime.now(datetime.UTC)
    feeds = rawvault.config.load_feeds(root)
    rows = [
        _probe_row(
            feed, states.get(feed.feed_id) or rawvault.ledger.ProbeState(), now
        )
        for feed in feeds.values()
    ]
    _json(
        {
            **counts,
            "freshness": rawvault.catalog.freshness(vault),
            "probes": rows,
        }
    )


@app.command("build-status-page")
def build_status_page(
    ctx: typer.Context,
    output: Annotated[pathlib.Path | None, typer.Option()] = None,
) -> None:
    """Generate a metadata-only dashboard from the local archive catalog."""
    root, vault, settings = _settings(ctx)
    catalog = vault / "catalog.db"
    if not catalog.is_file():
        rawvault.catalog.rebuild(vault)
    destination = output if output is not None else root / "status_site"
    feeds = {
        name: feed.model_copy(update={"enabled": feed.is_enabled(os.environ)})
        for name, feed in rawvault.config.load_feeds(root).items()
    }
    rawvault.dashboard.build(
        catalog,
        destination,
        feeds,
        settings.status_size_swing_pct,
    )
    _json({"files": ["index.html", "status.json"]})


@app.command("sync-cloud")
def sync_cloud(
    ctx: typer.Context,
    cold_mirror: Annotated[bool, typer.Option()] = False,
) -> None:
    """Copy local objects to the primary or verify a primary-to-mirror copy."""
    _, vault, _ = _settings(ctx)
    cloud = rawvault.storage.s3_compat.from_env()
    if cold_mirror:
        rawvault.storage.s3_compat.fetch_ledger(cloud, vault)
        rawvault.catalog.rebuild(vault)
        mirror = rawvault.storage.s3_compat.from_env("VAULT_MIRROR_")
        for digest, size in rawvault.catalog.blobs(vault):
            rawvault.storage.replication.replicate(
                cloud, mirror, vault, digest, size
            )
        for event in _ledger_paths(vault):
            rawvault.storage.s3_compat.upload_ledger(mirror, vault, event)
        _copy_provenance(
            rawvault.storage.provenance.Store(vault, cloud),
            rawvault.storage.provenance.Store(vault, mirror),
        )
        return
    rawvault.catalog.rebuild(vault)
    for digest, size in rawvault.catalog.blobs(vault):
        key = rawvault.storage.base.blob_key(digest)
        if not cloud.verify(key, digest, size, full_hash=True):
            cloud.put_file(vault / key, digest, size)
    for event in _ledger_paths(vault):
        rawvault.storage.s3_compat.upload_ledger(cloud, vault, event)
    _copy_provenance(
        rawvault.storage.provenance.Store(vault),
        rawvault.storage.provenance.Store(vault, cloud),
    )


def _copy_provenance(
    source: rawvault.storage.provenance.Store,
    destination: rawvault.storage.provenance.Store,
) -> None:
    for prefix in rawvault.storage.provenance.PREFIXES:
        for key in source.keys(prefix):
            if prefix == "provenance/licenses/":
                snapshot = rawvault.license_snapshots.read_snapshot(source, key)
                if snapshot.raw_sha256 and snapshot.blob_key:
                    if snapshot.blob_key != rawvault.storage.base.blob_key(
                        snapshot.raw_sha256
                    ):
                        raise ValueError("License snapshot blob key mismatch")
                    if source.cloud is not None and destination.cloud:
                        rawvault.storage.replication.replicate(
                            source.cloud,
                            destination.cloud,
                            source.root,
                            snapshot.raw_sha256,
                            snapshot.byte_size,
                        )
                    elif destination.cloud is not None:
                        destination.cloud.put_file(
                            source.root / snapshot.blob_key,
                            snapshot.raw_sha256,
                            snapshot.byte_size,
                        )
            destination.put_provenance_record(key, source.read(key))


def _ledger_paths(vault: pathlib.Path) -> list[pathlib.Path]:
    paths = (vault / "ledger").glob("year=*/month=*/day=*/*.json")
    return sorted(paths, key=lambda path: _ledger_order(path, vault))


def _ledger_order(
    path: pathlib.Path, vault: pathlib.Path
) -> tuple[datetime.datetime, str, str]:
    event = rawvault.ledger.read(path, path.relative_to(vault).as_posix())
    return rawvault.ledger.sort_key(event)


@app.command("mirror-local")
def mirror_local(ctx: typer.Context) -> None:
    """Copy verified objects from the primary to the local content store."""
    _, vault, _ = _settings(ctx)
    cloud = rawvault.storage.s3_compat.from_env()
    local = rawvault.storage.local.LocalCASBackend(vault)
    rawvault.storage.s3_compat.fetch_ledger(cloud, vault)
    rawvault.catalog.rebuild(vault)
    with tempfile.TemporaryDirectory(dir=vault) as scratch:
        path = pathlib.Path(scratch) / "blob.part"
        for digest, size in rawvault.catalog.blobs(vault):
            key = rawvault.storage.base.blob_key(digest)
            if local.verify(key, digest, size, full_hash=True):
                continue
            cloud.fetch_file(key, path)
            local.put_file(path, digest, size)


@app.command("export-scd2-spec")
def export_scd2_spec(ctx: typer.Context) -> None:
    """Emit primary-key and provenance guidance for downstream SCD2 tables."""
    feeds = rawvault.registry.discover(_root(ctx))
    _json(
        [
            {
                "feed_id": feed.feed_id,
                "business_keys": feed.primary_keys,
                "provenance_fields": [
                    "upstream_version",
                    "sha256",
                    "finished_at",
                ],
                "validity_fields": ["valid_from", "valid_to", "is_current"],
            }
            for feed in feeds.values()
        ]
    )


@app.command("snapshot-licenses")
def snapshot_licenses(
    ctx: typer.Context,
    feed: Annotated[list[str] | None, typer.Option()] = None,
    dry_run: Annotated[bool, typer.Option()] = False,
    require_cloud: Annotated[bool, typer.Option()] = False,
    no_anchor: Annotated[bool, typer.Option()] = False,
) -> None:
    """Capture publisher legal pages and optionally stamp their manifest."""
    root, vault, settings = _settings(ctx)
    store = rawvault.storage.provenance.open_store(
        vault, settings, require_cloud=require_cloud
    )
    feeds = rawvault.config.load_feeds(root)
    if feed and any(name not in feeds for name in feed):
        raise ValueError("Unknown feed identifier")
    selected = (
        tuple(feeds[name] for name in dict.fromkeys(feed))
        if feed
        else tuple(feeds.values())
    )
    if not dry_run:
        rawvault.alerts.ping("licenses", "start")
    ok = False
    try:
        rows, failed = rawvault.license_snapshots.capture(
            store, selected, settings, dry_run=dry_run
        )
        for key, row in rows:
            _json(
                {
                    "feed_id": row.feed_id,
                    "http_status": row.http_status,
                    "change_status": row.change_status,
                    "bytes": row.byte_size,
                    "raw_sha256_prefix": (row.raw_sha256 or "")[:12],
                    "blob_key": row.blob_key,
                    "provenance_key": key,
                    "error": row.error,
                }
            )
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary and not dry_run:
            with pathlib.Path(summary).open("a", encoding="utf-8") as report:
                for _, row in rows:
                    if row.change_status == "content_changed":
                        url = row.url.replace("`", "%60")
                        report.write(
                            f"- License wording changed for `{row.feed_id}` "
                            f"at `{url}`.\n"
                        )
        if rows and not dry_run and not no_anchor:
            entries = rawvault.timestamps.license_entries(
                store, [key for key, _ in rows]
            )
            _, status = rawvault.timestamps.stamp(
                store,
                rawvault.timestamps.configured_calendars(settings),
                "licenses",
                entries=entries,
            )
            if status is not None:
                _timestamp_summary(status)
                failed |= status.status == "stamp_failed"
        if failed:
            raise ValueError("License provenance run reported failures")
        ok = True
    finally:
        if not dry_run:
            rawvault.alerts.ping(
                "licenses", "success" if ok else "fail", "License provenance"
            )


def _timestamp_summary(status: rawvault.timestamps.Status) -> None:
    _json(
        {
            "manifest_key": status.manifest_key,
            "manifest_sha256_prefix": status.manifest_sha256[:12],
            "status": status.status,
            "calendars_succeeded": [
                rawvault.config.provenance_host(url)
                for url in status.calendars_succeeded
            ],
            "ots_objects": [
                {
                    "key": proof.key,
                    "bytes": proof.byte_size,
                    "sha256_prefix": proof.sha256[:12],
                }
                for proof in status.receipts
            ],
            "bitcoin_block_height": status.bitcoin_block_height,
            "errors": status.errors,
        }
    )


@app.command("stamp-timestamps")
def stamp_timestamps(
    ctx: typer.Context,
    scope: Annotated[rawvault.timestamps.Scope, typer.Option()],
    file: Annotated[pathlib.Path | None, typer.Option()] = None,
    digest_sha256: Annotated[str | None, typer.Option()] = None,
    record_id: Annotated[str | None, typer.Option()] = None,
    category: Annotated[str | None, typer.Option()] = None,
    dry_run: Annotated[bool, typer.Option()] = False,
    require_cloud: Annotated[bool, typer.Option()] = False,
) -> None:
    """Stamp an archive rollup or a digest-only local track record."""
    _, vault, settings = _settings(ctx)
    store = rawvault.storage.provenance.open_store(
        vault, settings, require_cloud=require_cloud
    )
    entries = None
    if scope != "track_record" and (file or digest_sha256 or category):
        raise ValueError(
            "File, digest and category apply only to track records"
        )
    if scope == "track_record" and (
        file is not None or digest_sha256 is not None
    ):
        record_id = record_id or uuid.uuid4().hex
        entries = (
            rawvault.timestamps.track_entry(
                file, digest_sha256, record_id, category or "private"
            ),
        )
    if scope == "track_record" and entries is None and record_id is None:
        raise ValueError("Track record requires a file, digest or existing ID")
    manifest, status = rawvault.timestamps.stamp(
        store,
        rawvault.timestamps.configured_calendars(settings),
        scope,
        entries=entries,
        record_id=record_id,
        dry_run=dry_run,
    )
    if status:
        _timestamp_summary(status)
        if status.status == "stamp_failed":
            raise ValueError("No calendar accepted the manifest commitment")
    elif manifest:
        _json(
            {
                "manifest_key": manifest.key,
                "manifest_sha256_prefix": manifest.sha256[:12],
                "entry_count": manifest.entry_count,
                "dry_run": dry_run,
            }
        )
    else:
        typer.echo("No new archive objects to stamp")


@app.command("upgrade-timestamps")
def upgrade_timestamps(
    ctx: typer.Context,
    scope: Annotated[rawvault.timestamps.ScopeFilter, typer.Option()] = "all",
    verify_bitcoin: Annotated[bool, typer.Option()] = False,
    dry_run: Annotated[bool, typer.Option()] = False,
    require_cloud: Annotated[bool, typer.Option()] = False,
) -> None:
    """Upgrade pending commitments and optionally corroborate Bitcoin blocks."""
    _, vault, settings = _settings(ctx)
    store = rawvault.storage.provenance.open_store(
        vault, settings, require_cloud=require_cloud
    )
    source = (
        os.environ.get("OTS_VERIFY_ESPLORA_URL") if verify_bitcoin else None
    )
    if verify_bitcoin and not source:
        raise ValueError("--verify-bitcoin requires OTS_VERIFY_ESPLORA_URL")
    results = rawvault.timestamps.upgrade(
        store,
        rawvault.timestamps.configured_calendars(settings),
        scope,
        source,
        dry_run=dry_run,
    )
    for status in results:
        _timestamp_summary(status)
    if any(status.status == "verification_failed" for status in results):
        if not dry_run and os.environ.get("GITHUB_ACTIONS") != "true":
            rawvault.alerts.notify(
                "Rawvault OpenTimestamps proof verification failed.",
                urgent=True,
            )
        raise ValueError("Timestamp proof verification failed")
    if not results:
        typer.echo("No timestamp status changed")


@app.command("verify-timestamps")
def verify_timestamps(
    ctx: typer.Context,
    scope: Annotated[rawvault.timestamps.ScopeFilter, typer.Option()] = "all",
    offline: Annotated[bool, typer.Option()] = False,
) -> None:
    """Check manifest linkage, detached proofs and optional Bitcoin headers."""
    _, vault, settings = _settings(ctx)
    store = rawvault.storage.provenance.open_store(
        vault, settings, require_cloud=False
    )
    source = None if offline else os.environ.get("OTS_VERIFY_ESPLORA_URL")
    results = rawvault.timestamps.verify(store, settings, scope, source)
    for status in results:
        _timestamp_summary(status)
    if any(
        status.status in {"stamp_failed", "verification_failed"}
        for status in results
    ):
        raise ValueError("Timestamp chain includes an unsuccessful proof")
    if not results:
        typer.echo("No timestamp manifests found")


def main() -> None:
    """Run the command line with sanitized domain and filesystem errors."""
    try:
        app()
    except filelock.Timeout:
        typer.echo(
            "Archive lock is busy. Retry after the active run.", err=True
        )
        raise SystemExit(1) from None
    except (ValueError, OSError, RuntimeError) as error:
        if isinstance(error, OSError):
            typer.echo(
                f"Archive operation failed ({type(error).__name__}).", err=True
            )
        else:
            typer.echo(str(error), err=True)
        raise SystemExit(1) from None
