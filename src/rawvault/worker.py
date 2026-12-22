"""Run one adapter with scoped networking and no storage credentials."""

import argparse
import datetime
import logging
import os
import pathlib
from collections.abc import Mapping

import pydantic

import rawvault.config
import rawvault.contracts
import rawvault.ledger
import rawvault.net
import rawvault.registry
import rawvault.validate


class Request(pydantic.BaseModel):
    """Trusted inputs written by the controller for a single worker."""

    model_config = pydantic.ConfigDict(strict=True, frozen=True, extra="forbid")

    state: tuple[rawvault.contracts.FeedStateSnapshot, ...] = ()
    profile: str | None = None
    only_resource: str | None = None
    max_bytes: int | None = None
    force_accept_anomaly: bool = False
    force_full_fetch: bool = False
    audit: bool = False


class Outcome(pydantic.BaseModel):
    """Bounded, sanitized subprocess result returned to the controller."""

    model_config = pydantic.ConfigDict(strict=True, frozen=True, extra="forbid")

    observations: tuple[rawvault.ledger.Observation, ...] = ()
    error: str | None = None
    http_status: int | None = None
    hosts: tuple[str, ...] = ()
    discovery_url: str | None = None
    targets: int = 0
    retry_after: str | None = None


class Context:
    """Expose only feed-owned environment and scoped discovery operations."""

    def __init__(
        self,
        settings: rawvault.config.Settings,
        config: rawvault.config.FeedConfig,
        request: Request,
        client: rawvault.net.ScopedHttpClient,
    ) -> None:
        """Bind a feed declaration, state snapshot and scoped client."""
        self.settings = settings
        self.config = config
        self.profile = request.profile
        self.discovery_url: str | None = None
        self._state = {entry.resource_id: entry for entry in request.state}
        self._client = client

    def get_json(
        self, url: str, *, headers: Mapping[str, str] | None = None
    ) -> object:
        """Fetch bounded JSON from a configured public API."""
        self.discovery_url = rawvault.net.canonical_url(url)
        return self._client.get_json(url, headers=headers)

    def get_text(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        robots: bool = True,
    ) -> str:
        """Fetch bounded text with optional HTML robots enforcement."""
        self.discovery_url = rawvault.net.canonical_url(url)
        return self._client.get_text(url, headers=headers, robots=robots)

    def join_url(self, base: str, url: str) -> str:
        """Resolve a publisher link without granting network permission."""
        return rawvault.net.join_url(base, url)

    def env(self, name: str) -> str | None:
        """Return a value only for a name declared by this feed."""
        if name in (
            *self.config.required_env_vars,
            *self.config.optional_env_vars,
        ):
            return os.environ.get(name)
        return None

    def state(
        self, resource_id: str
    ) -> rawvault.contracts.FeedStateSnapshot | None:
        """Return the latest known archive and frontier state."""
        return self._state.get(resource_id)


def _failure(
    target: rawvault.contracts.FetchTarget,
    previous: rawvault.contracts.FeedStateSnapshot | None,
    reason: str,
    delay: float | None = None,
    *,
    quarantined: bool = False,
) -> rawvault.ledger.Observation:
    failures = (previous.consecutive_failures if previous else 0) + 1
    wait = max(min(3600, 30 * 2 ** min(failures, 7)), delay or 0)
    retry = datetime.datetime.now(datetime.UTC) + datetime.timedelta(
        seconds=wait
    )
    return rawvault.ledger.Observation(
        resource_id=target.resource_id,
        url=rawvault.net.canonical_url(target.url),
        status="quarantined" if quarantined else "failed",
        upstream_version=target.upstream_version,
        consecutive_failures=failures,
        retry_after=retry.isoformat(),
        error=reason,
    )


def _unchanged(
    target: rawvault.contracts.FetchTarget,
    previous: rawvault.contracts.FeedStateSnapshot,
    probe: str,
) -> rawvault.ledger.Observation:
    return rawvault.ledger.Observation(
        resource_id=target.resource_id,
        url=rawvault.net.canonical_url(target.url),
        status="unchanged",
        sha256=previous.last_sha256,
        size=previous.last_size,
        etag=previous.last_etag,
        last_modified=previous.last_modified,
        upstream_version=target.upstream_version
        or previous.last_upstream_version,
        tags=(*target.tags, f"probe:{probe}"),
        validator_scope=previous.last_validator_scope,
    )


def _backstop_due(
    previous: rawvault.contracts.FeedStateSnapshot, hours: int | None
) -> bool:
    if hours is None:
        return False
    if previous.last_full_fetch_at is None:
        return True
    elapsed = datetime.datetime.now(
        datetime.UTC
    ) - datetime.datetime.fromisoformat(previous.last_full_fetch_at)
    return elapsed.total_seconds() >= 3600 * hours


def _head_matches(
    client: rawvault.net.ScopedHttpClient,
    resolved: rawvault.contracts.ResolvedDownload,
    previous: rawvault.contracts.FeedStateSnapshot,
    *,
    html_index: bool = False,
) -> bool:
    try:
        with client.open(
            resolved.url,
            headers=resolved.headers,
            method="HEAD",
            html_index=html_index,
        ) as response:
            if rawvault.net.validator_scope(str(response.url)) != (
                previous.last_validator_scope
            ):
                return False
            etag = response.headers.get("etag")
            modified = response.headers.get("last-modified")
            length = response.headers.get("content-length")
    except rawvault.net.NetworkError as error:
        if error.status in {405, 501}:
            return False
        raise
    if etag is not None and etag != previous.last_etag:
        return False
    if modified is not None and modified != previous.last_modified:
        return False
    same_length = length == str(previous.last_size)
    if length is not None and not same_length:
        return False
    strong_tag = bool(etag and not etag.startswith("W/"))
    return strong_tag or bool(modified and same_length)


def _download(
    ctx: Context,
    client: rawvault.net.ScopedHttpClient,
    adapter: rawvault.contracts.FeedAdapter,
    request: Request,
    target: rawvault.contracts.FetchTarget,
    destination: pathlib.Path,
) -> rawvault.ledger.Observation:
    previous = ctx.state(target.resource_id)
    if previous and previous.retry_after and not request.force_accept_anomaly:
        retry = datetime.datetime.fromisoformat(previous.retry_after)
        if retry > datetime.datetime.now(datetime.UTC):
            return rawvault.ledger.Observation(
                resource_id=target.resource_id,
                url=rawvault.net.canonical_url(target.url),
                status="deferred",
                retry_after=previous.retry_after,
                consecutive_failures=previous.consecutive_failures,
            )
    try:
        locator = rawvault.net.canonical_url(target.url)
        reusable = (
            previous
            if previous
            and previous.last_sha256
            and previous.last_url == locator
            and (
                not target.upstream_version
                or target.upstream_version == previous.last_upstream_version
            )
            and not request.force_full_fetch
            and not _backstop_due(
                previous, ctx.config.backstop_full_fetch_hours
            )
            else None
        )
        if reusable and target.skip_unchanged and target.upstream_version:
            return _unchanged(target, reusable, "metadata")
        resolved = adapter.resolve(ctx, target)
        check_robots = target.check_robots or target.format == "html"
        validators = None
        if reusable and ctx.config.probe_head:
            if _head_matches(
                client, resolved, reusable, html_index=check_robots
            ):
                return _unchanged(target, reusable, "head")
        elif reusable and reusable.last_validator_scope is not None:
            validators = rawvault.net.ConditionalRequest(
                reusable.last_etag,
                reusable.last_modified,
                reusable.last_validator_scope,
            )
        limits = [
            limit
            for limit in (
                ctx.config.max_bytes,
                ctx.settings.max_bytes,
                target.max_bytes,
                request.max_bytes,
            )
            if limit is not None
        ]
        with client.open(
            resolved.url,
            conditional=validators,
            headers=resolved.headers,
            html_index=check_robots,
        ) as response:
            blob = rawvault.validate.stage_response(
                response,
                destination,
                format=target.format,
                min_bytes=max(
                    ctx.config.min_bytes or 0, ctx.settings.min_bytes
                ),
                max_bytes=min(limits),
                chunk_size=ctx.settings.chunk_size,
                expansion_ratio=ctx.settings.zip_ratio_cap,
                zip_members=ctx.settings.zip_member_cap,
                max_expanded_bytes=ctx.settings.max_expanded_bytes,
            )
            etag = response.headers.get("etag")
            modified = response.headers.get("last-modified")
            source_url = rawvault.net.redact_url(str(response.url))
            scope = (
                rawvault.net.validator_scope(str(response.url))
                if etag or modified
                else None
            )
        if blob is None:
            if (
                previous is None
                or previous.last_sha256 is None
                or validators is None
            ):
                return _failure(target, previous, "unexpected 304 response")
            return _unchanged(target, previous, "conditional")
        post_check = adapter.post_check(ctx, target, destination)
        if not post_check.accepted:
            return _failure(
                target, previous, "adapter post-check rejected data"
            )
        median = previous.median_bytes if previous else None
        if (
            previous
            and median is not None
            and not post_check.expect_size_drop
            and len(previous.byte_history) >= ctx.settings.anomaly_min_samples
            and rawvault.validate.quarantine_anomaly(
                destination,
                destination.parent.parent.parent
                / "quarantine"
                / ctx.config.feed_id,
                expected_bytes=median,
                actual_bytes=blob.size,
                ratio=ctx.settings.anomaly_min_ratio,
                force_accept=request.force_accept_anomaly,
            )
        ):
            return _failure(
                target, previous, "byte-drop anomaly", quarantined=True
            )
        tags = (*target.tags, *post_check.tags)
        if post_check.expect_size_drop:
            tags = (*tags, rawvault.contracts.EXPECTED_SIZE_DROP_TAG)
        same_blob = previous and (blob.sha256, blob.size) == (
            previous.last_sha256,
            previous.last_size,
        )
        return rawvault.ledger.Observation(
            resource_id=target.resource_id,
            url=locator,
            source_url=source_url,
            status="verified" if same_blob else "archived",
            sha256=blob.sha256,
            size=blob.size,
            etag=etag,
            last_modified=modified,
            validator_scope=scope,
            upstream_version=target.upstream_version,
            tags=tags,
        )
    except rawvault.net.NetworkError as error:
        status = f" HTTP {error.status}" if error.status is not None else ""
        return _failure(
            target, previous, f"network error{status}", error.retry_after
        )
    except rawvault.validate.ValidationError as error:
        return _failure(target, previous, str(error))
    except (OSError, ValueError, KeyError, TypeError) as error:
        return _failure(target, previous, type(error).__name__)


def _process(
    root: pathlib.Path, feed_id: str, staging: pathlib.Path, request: Request
) -> Outcome:
    settings = rawvault.config.load_settings(root)
    config, adapter = rawvault.registry.load(root, feed_id)
    if request.profile is not None and request.profile not in config.profiles:
        return Outcome(error="Unknown publisher resource profile")
    missing = [
        name for name in config.required_env_vars if not os.environ.get(name)
    ]
    if missing:
        return Outcome(
            error=f"Missing declared environment names: {', '.join(missing)}"
        )
    rate = config.rate_per_second
    if config.rate_limit_env_var and os.environ.get(config.rate_limit_env_var):
        rate = config.keyed_rate_per_second or rate
    with rawvault.net.ScopedHttpClient(
        settings, config, rate_per_second=rate
    ) as client:
        context = Context(settings, config, request, client)
        try:
            targets = tuple(adapter.discover(context))
        except rawvault.net.NetworkError as error:
            retry_at = None
            if error.retry_after is not None:
                now = datetime.datetime.now(datetime.UTC)
                retry_at = (
                    now + datetime.timedelta(seconds=error.retry_after)
                ).isoformat()
            return Outcome(
                error=str(error),
                http_status=error.status,
                hosts=client.hops,
                discovery_url=context.discovery_url,
                retry_after=retry_at,
            )
        except (ValueError, KeyError, TypeError) as error:
            return Outcome(
                error=f"Discovery failed ({type(error).__name__})",
                http_status=client.last_status,
                hosts=client.hops,
                discovery_url=context.discovery_url,
            )
        if request.only_resource:
            targets = tuple(
                target
                for target in targets
                if target.resource_id == request.only_resource
                or target.resource_id.startswith(request.only_resource + "/")
            )
        if not targets:
            return Outcome(
                error="No matching resources discovered",
                http_status=client.last_status,
                hosts=client.hops,
                discovery_url=context.discovery_url,
            )
        if len({target.resource_id for target in targets}) != len(targets):
            return Outcome(error="Discovery returned duplicate resource IDs")
        if request.audit:
            return Outcome(
                http_status=client.last_status,
                hosts=client.hops,
                discovery_url=context.discovery_url,
                targets=len(targets),
            )
        observations = tuple(
            _download(
                context,
                client,
                adapter,
                request,
                target,
                staging / f"{index}.part",
            )
            for index, target in enumerate(targets)
        )
    return Outcome(observations=observations, targets=len(targets))


def main() -> int:
    """Read controller inputs and write the worker outcome."""
    logging.disable(logging.CRITICAL)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--feed", required=True)
    parser.add_argument("--root", type=pathlib.Path, required=True)
    arguments = parser.parse_args()
    staging = pathlib.Path(os.environ["RAWVAULT_STAGING_DIR"])
    request = Request.model_validate_json(
        (staging / "request.json").read_bytes()
    )
    outcome = _process(arguments.root, arguments.feed, staging, request)
    (staging / "outcome.json").write_text(
        outcome.model_dump_json(), encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
