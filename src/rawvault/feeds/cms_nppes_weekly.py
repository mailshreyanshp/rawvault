"""Discover the current weekly incremental NPPES ZIP."""

import datetime
import pathlib
import re

import rawvault.contracts
import rawvault.discovery

_ARCHIVE = re.compile(
    r"NPPES_Data_Dissemination_(\d{6})_(\d{6})_Weekly_V2\.zip", re.IGNORECASE
)


class Adapter:
    """Select only the expected version 2 archive subtype."""

    def discover(
        self, ctx: rawvault.contracts.FeedContext
    ) -> tuple[rawvault.contracts.FetchTarget, ...]:
        """Choose the greatest valid publisher date on the official index."""
        url = ctx.config.discovery_url
        candidates: dict[datetime.date, set[str]] = {}
        for link in rawvault.discovery.publisher_links(ctx.get_text(url), url):
            prefix, _, filename = link.href.rpartition("/")
            if prefix != url.rpartition("/")[0]:
                continue
            match = _ARCHIVE.fullmatch(filename)
            if match is None:
                continue
            try:
                dates = tuple(
                    datetime.datetime.strptime(value, "%m%d%y").date()
                    for value in match.groups()
                )
            except ValueError:
                continue
            if dates[0] <= dates[-1]:
                candidates.setdefault(dates[-1], set()).add(link.href)
        if not candidates:
            raise ValueError("No eligible NPPES archive was found")
        latest = max(candidates)
        links = candidates[latest]
        if len(links) != 1:
            raise ValueError("Ambiguous NPPES archive for latest date")
        return (
            rawvault.contracts.FetchTarget(
                "archive",
                links.pop(),
                "zip",
                upstream_version=latest.isoformat(),
                check_robots=True,
            ),
        )

    def resolve(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
    ) -> rawvault.contracts.ResolvedDownload:
        """Fetch the selected ZIP without modifying its bytes."""
        return rawvault.contracts.ResolvedDownload(target.url)

    def post_check(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
        path: pathlib.Path,
    ) -> rawvault.contracts.PostCheckResult:
        """Accept the ZIP after the core's bounded format and CRC checks."""
        return rawvault.contracts.PostCheckResult()


ADAPTER = Adapter()
