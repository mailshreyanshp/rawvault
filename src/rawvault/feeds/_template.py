"""Illustrate the four adapter patterns with synthetic discovery shapes."""

import collections.abc
import pathlib
from typing import cast

import rawvault.contracts
import rawvault.discovery

_FORMATS = frozenset({"csv", "json", "jsonl", "xml", "zip", "gz"})


class ExampleAdapter:
    """Use an explicit configuration pattern for a newly scaffolded feed."""

    def discover(
        self, ctx: rawvault.contracts.FeedContext
    ) -> collections.abc.Iterable[rawvault.contracts.FetchTarget]:
        """Yield direct, directory, download-ticket, or per-page targets."""
        raw_format = ctx.config.options.get("format", "csv")
        if not isinstance(raw_format, str) or raw_format not in _FORMATS:
            raise ValueError("Unsupported archived format")
        file_format = cast(rawvault.contracts.ResourceFormat, raw_format)
        url = ctx.config.discovery_url
        if ctx.config.pattern == "directory_index":
            for link in rawvault.discovery.links(ctx.get_text(url)):
                if link.href.endswith(f".{file_format}"):
                    yield rawvault.contracts.FetchTarget(
                        link.href, ctx.join_url(url, link.href), file_format
                    )
        elif ctx.config.pattern == "paginated_api":
            yield from self._pages(ctx, url, file_format)
        else:
            yield rawvault.contracts.FetchTarget("resource", url, file_format)

    def resolve(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
    ) -> rawvault.contracts.ResolvedDownload:
        """Accommodate a publisher-provided download ticket where required."""
        if ctx.config.pattern == "multi_step_download":
            ticket = rawvault.discovery.mapping(ctx.get_json(target.url))
            url = rawvault.discovery.text(ticket.get("download_url"))
            return rawvault.contracts.ResolvedDownload(
                ctx.join_url(target.url, url)
            )
        return rawvault.contracts.ResolvedDownload(target.url)

    def post_check(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
        path: pathlib.Path,
    ) -> rawvault.contracts.PostCheckResult:
        """Accept the common format checks until the feed adds its own."""
        return rawvault.contracts.PostCheckResult()

    def _pages(
        self,
        ctx: rawvault.contracts.FeedContext,
        start: str,
        file_format: rawvault.contracts.ResourceFormat,
    ) -> collections.abc.Iterable[rawvault.contracts.FetchTarget]:
        url = start
        visited: set[str] = set()
        for _ in range(1000):
            if url in visited:
                raise ValueError("Pagination cursor repeated")
            visited.add(url)
            page = rawvault.discovery.mapping(ctx.get_json(url))
            for value in rawvault.discovery.items(page.get("items")):
                row = rawvault.discovery.mapping(value)
                resource = rawvault.discovery.text(row.get("id"))
                href = rawvault.discovery.text(row.get("url"))
                yield rawvault.contracts.FetchTarget(
                    resource, ctx.join_url(url, href), file_format
                )
            successor = page.get("next")
            if successor is None:
                return
            url = ctx.join_url(url, rawvault.discovery.text(successor))
        raise ValueError("Pagination bound exceeded")


ADAPTER = ExampleAdapter()
