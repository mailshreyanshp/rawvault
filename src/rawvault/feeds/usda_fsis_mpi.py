"""Archive the active and rolling inactive USDA FSIS directories."""

import pathlib

import rawvault.contracts
import rawvault.discovery


class Adapter:
    """Keep the two establishment datasets as independent resources."""

    def discover(
        self, ctx: rawvault.contracts.FeedContext
    ) -> tuple[rawvault.contracts.FetchTarget, ...]:
        """Find the current inactive CSV without choosing a dated filename."""
        index = ctx.config.discovery_url
        inactive = {
            ctx.join_url(index, link.href)
            for link in rawvault.discovery.links(ctx.get_text(index))
            if "inactive" in f"{link.text} {link.href}".casefold()
            and link.href.split("?", 1)[0].casefold().endswith(".csv")
        }
        if len(inactive) != 1:
            raise ValueError("Expected one Inactive MPI Directory CSV")
        return (
            rawvault.contracts.FetchTarget(
                "active_mpi",
                rawvault.discovery.text(ctx.config.options["active_url"]),
                "json",
                tags=ctx.config.tags,
            ),
            rawvault.contracts.FetchTarget(
                "inactive_mpi", inactive.pop(), "csv", tags=ctx.config.tags
            ),
        )

    def resolve(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
    ) -> rawvault.contracts.ResolvedDownload:
        """Use the publisher's API or bulk CSV URL."""
        return rawvault.contracts.ResolvedDownload(target.url)

    def post_check(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
        path: pathlib.Path,
    ) -> rawvault.contracts.PostCheckResult:
        """Use the core format checks for each representation."""
        return rawvault.contracts.PostCheckResult()


ADAPTER = Adapter()
