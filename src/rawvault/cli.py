"""Operate a local or S3-compatible rawvault archive."""

import datetime
import json
import os
import pathlib
import shutil
import tempfile
from typing import Annotated, cast

import filelock
import typer

import rawvault.catalog
import rawvault.config
import rawvault.dashboard
import rawvault.ledger
import rawvault.net
import rawvault.polling
import rawvault.registry
import rawvault.runner
import rawvault.scaffold
import rawvault.storage.base
import rawvault.storage.local
import rawvault.storage.replication
import rawvault.storage.s3_compat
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
        return
    rawvault.catalog.rebuild(vault)
    for digest, size in rawvault.catalog.blobs(vault):
        key = rawvault.storage.base.blob_key(digest)
        if not cloud.verify(key, digest, size, full_hash=True):
            cloud.put_file(vault / key, digest, size)
    for event in _ledger_paths(vault):
        rawvault.storage.s3_compat.upload_ledger(cloud, vault, event)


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
