"""Discover the EPA ECHO Exporter and FRS facilities/linkage archives."""

import pathlib

import rawvault.contracts
import rawvault.discovery

_LABELS = (
    ("echo_exporter", "echo exporter (zip)"),
    ("frs_facilities", "frs facilities and linkages (zip)"),
)


class EpaEchoAdapter:
    """Discover both heavy EPA archives with individual byte ceilings."""

    def discover(
        self, ctx: rawvault.contracts.FeedContext
    ) -> tuple[rawvault.contracts.FetchTarget, ...]:
        """Match official links without relying on hardcoded ZIP paths."""
        base = ctx.config.discovery_url
        links = rawvault.discovery.links(ctx.get_text(base))
        targets: list[rawvault.contracts.FetchTarget] = []
        for resource, label in _LABELS:
            candidates = {
                ctx.join_url(base, link.href)
                for link in links
                if link.text.casefold().startswith(label)
            }
            if len(candidates) != 1:
                raise ValueError("Expected one distinct link per EPA archive")
            max_bytes = ctx.config.options.get(f"{resource}_max_bytes")
            if type(max_bytes) is not int or max_bytes <= 0:
                raise ValueError("EPA archive requires a positive byte ceiling")
            targets.append(
                rawvault.contracts.FetchTarget(
                    resource, candidates.pop(), "zip", max_bytes=max_bytes
                )
            )
        return tuple(targets)

    def resolve(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
    ) -> rawvault.contracts.ResolvedDownload:
        """Use the archive URL discovered on the official index."""
        return rawvault.contracts.ResolvedDownload(target.url)

    def post_check(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
        path: pathlib.Path,
    ) -> rawvault.contracts.PostCheckResult:
        """Accept the ZIP after the engine's structural and CRC checks."""
        return rawvault.contracts.PostCheckResult()


ADAPTER = EpaEchoAdapter()
