"""Define the immutable interface between the crawler and its feed adapters."""

import collections.abc
import dataclasses
import pathlib
import statistics
import types
from typing import Literal, Protocol

import rawvault.config

ResourceFormat = Literal["csv", "html", "json", "jsonl", "xml", "zip", "gz"]
EXPECTED_SIZE_DROP_TAG = "expected_size_drop"


@dataclasses.dataclass(frozen=True, slots=True)
class FetchTarget:
    """Describe a stable resource and its current upstream locator."""

    resource_id: str
    url: str
    format: ResourceFormat
    upstream_version: str = ""
    max_bytes: int | None = None
    tags: tuple[str, ...] = ()
    skip_unchanged: bool = False
    check_robots: bool = False


@dataclasses.dataclass(frozen=True, slots=True)
class ResolvedDownload:
    """Carry the fetch URL and any request headers needed for retrieval."""

    url: str
    headers: collections.abc.Mapping[str, str] | None = None

    def __post_init__(self) -> None:
        """Freeze caller-provided headers."""
        if self.headers is not None:
            object.__setattr__(
                self, "headers", types.MappingProxyType(dict(self.headers))
            )


@dataclasses.dataclass(frozen=True, slots=True)
class PageBatch:
    """Describe a page of resources and the successor cursor, if present."""

    targets: tuple[FetchTarget, ...]
    next_cursor: str | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class PostCheckResult:
    """Report an adapter-level check of a validated staged payload."""

    accepted: bool = True
    tags: tuple[str, ...] = ()
    reason: str = ""
    expect_size_drop: bool = False


@dataclasses.dataclass(frozen=True, slots=True)
class FeedStateSnapshot:
    """Expose the durable state of a resource before a crawl."""

    resource_id: str
    last_etag: str | None = None
    last_modified: str | None = None
    last_upstream_version: str = ""
    last_sha256: str | None = None
    last_size: int | None = None
    byte_history: tuple[int, ...] = ()
    retry_after: str | None = None
    consecutive_failures: int = 0
    last_validator_scope: str | None = None
    last_url: str | None = None
    last_checked_at: str | None = None
    last_success_at: str | None = None
    last_changed_at: str | None = None
    last_full_fetch_at: str | None = None

    @property
    def median_bytes(self) -> int | None:
        """Return the median of the bounded size history, if recorded."""
        return (
            int(statistics.median(self.byte_history))
            if self.byte_history
            else None
        )


@dataclasses.dataclass(frozen=True, slots=True)
class FrontierEntry:
    """Record when and where a known resource can be resumed."""

    resource_id: str
    url: str = ""
    retry_after: str | None = None
    consecutive_failures: int = 0
    cursor: str | None = None


class FeedContext(Protocol):
    """Give adapters scoped network access and read-only prior state."""

    @property
    def settings(self) -> rawvault.config.Settings:
        """Return shared settings."""

    @property
    def config(self) -> rawvault.config.FeedConfig:
        """Return the declaration of this feed."""

    @property
    def profile(self) -> str | None:
        """Return an optional publisher resource profile for this run."""

    def get_json(
        self,
        url: str,
        *,
        headers: collections.abc.Mapping[str, str] | None = None,
    ) -> object:
        """Retrieve bounded JSON metadata under the feed's network policy."""

    def get_text(
        self,
        url: str,
        *,
        headers: collections.abc.Mapping[str, str] | None = None,
        robots: bool = True,
    ) -> str:
        """Retrieve bounded text with HTML-index robots policy by default."""

    def join_url(self, base: str, url: str) -> str:
        """Resolve a relative reference without requesting it."""

    def env(self, name: str) -> str | None:
        """Return a value only for a declared feed environment name."""

    def state(self, resource_id: str) -> FeedStateSnapshot | None:
        """Look up previously recorded state for a resource."""


class FeedAdapter(Protocol):
    """Discover, resolve and check an independently scheduled public feed."""

    def discover(
        self, ctx: FeedContext
    ) -> collections.abc.Iterable[FetchTarget]:
        """Yield current resource targets without downloading bulk content."""

    def resolve(
        self, ctx: FeedContext, target: FetchTarget
    ) -> ResolvedDownload:
        """Resolve a target to the URL and headers for its final request."""

    def post_check(
        self, ctx: FeedContext, target: FetchTarget, path: pathlib.Path
    ) -> PostCheckResult:
        """Check a staged payload after common format validation."""
