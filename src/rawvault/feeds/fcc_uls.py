"""Discover public ULS license archives from FCC directory indexes."""

import collections.abc
import pathlib
import re
import zipfile

import rawvault.contracts
import rawvault.discovery

_DAILY = re.compile(
    r"l_(?:mw|cl|cg|mk|lp|mi|lc|fc|lb|pg)_(?:mon|tue|wed|thu|fri|sat|sun)"
    r"\.zip",
    re.IGNORECASE | re.ASCII,
)
_COMPLETE = frozenset(
    {
        "l_cell.zip",
        "l_coast.zip",
        "l_frc.zip",
        "l_lmbcast.zip",
        "l_lmcomm.zip",
        "l_lmpriv.zip",
        "l_market.zip",
        "l_micro.zip",
        "l_paging.zip",
    }
)
_COUNTS_ONLY_NAMES = frozenset({"counts", "counts.dat", "counts.txt"})


class UlsAdapter:
    """Choose scoped daily license deltas and weekly complete snapshots."""

    def discover(
        self, ctx: rawvault.contracts.FeedContext
    ) -> collections.abc.Iterable[rawvault.contracts.FetchTarget]:
        """Accept only allowlisted relative ZIP basenames without traversal."""
        profiles = (ctx.profile,) if ctx.profile else ctx.config.profiles
        for profile in profiles:
            yield from self._discover_profile(
                ctx, complete=profile == "complete"
            )

    def _discover_profile(
        self, ctx: rawvault.contracts.FeedContext, *, complete: bool
    ) -> collections.abc.Iterator[rawvault.contracts.FetchTarget]:
        url = ctx.config.discovery_url
        limit = ctx.config.options.get("delta_max_bytes", 16_777_216)
        if type(limit) is not int or limit <= 0:
            raise ValueError("delta_max_bytes must be a positive integer")
        if complete:
            url = rawvault.discovery.text(
                ctx.config.options.get("complete_discovery_url")
            )
        seen: set[str] = set()
        for link in rawvault.discovery.links(ctx.get_text(url)):
            name = link.href.lower()
            eligible = name in _COMPLETE if complete else _DAILY.fullmatch(name)
            if not eligible or name in seen:
                continue
            seen.add(name)
            group = "complete" if complete else "daily"
            yield rawvault.contracts.FetchTarget(
                resource_id=f"{group}/{name}",
                url=ctx.join_url(url, link.href),
                format="zip",
                max_bytes=ctx.config.max_bytes if complete else limit,
                tags=("weekly_complete",) if complete else ("daily_delta",),
            )

    def resolve(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
    ) -> rawvault.contracts.ResolvedDownload:
        """Use the archive URL discovered from the publisher."""
        return rawvault.contracts.ResolvedDownload(target.url)

    def post_check(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
        path: pathlib.Path,
    ) -> rawvault.contracts.PostCheckResult:
        """Identify official counts-only deltas and entity privacy caveats."""
        with zipfile.ZipFile(path) as archive:
            names = {
                pathlib.PurePosixPath(info.filename).name.lower()
                for info in archive.infolist()
                if not info.is_dir()
            }
        if names and names <= _COUNTS_ONLY_NAMES:
            if target.resource_id.startswith("complete/"):
                return rawvault.contracts.PostCheckResult(
                    accepted=False, reason="Weekly archive contains only counts"
                )
            return rawvault.contracts.PostCheckResult(
                tags=("empty_delta",), expect_size_drop=True
            )
        tags = ("contains_en_mailing_addresses",) if "en.dat" in names else ()
        return rawvault.contracts.PostCheckResult(tags=tags)


ADAPTER = UlsAdapter()
