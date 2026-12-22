"""Archive registered San Francisco business locations by publication."""

import csv
import pathlib

import rawvault.contracts
import rawvault.discovery


class Adapter:
    """Check rowsUpdatedAt before fetching the complete DataSF export."""

    def discover(
        self, ctx: rawvault.contracts.FeedContext
    ) -> tuple[rawvault.contracts.FetchTarget, ...]:
        """Discover the CSV and its row-publication timestamp."""
        view = rawvault.discovery.mapping(
            ctx.get_json(ctx.config.discovery_url)
        )
        version = view.get("rowsUpdatedAt")
        if (
            view.get("id") != "g8m3-pdis"
            or type(version) is not int
            or version < 1
        ):
            raise ValueError("Invalid DataSF row-publication metadata")
        export = rawvault.discovery.text(ctx.config.options["export_url"])
        return (
            rawvault.contracts.FetchTarget(
                "registered_business_locations",
                export,
                "csv",
                upstream_version=str(version),
                tags=ctx.config.tags,
                skip_unchanged=True,
            ),
        )

    def resolve(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
    ) -> rawvault.contracts.ResolvedDownload:
        """Use the full publisher export on data.sf.gov."""
        return rawvault.contracts.ResolvedDownload(target.url)

    def post_check(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
        path: pathlib.Path,
    ) -> rawvault.contracts.PostCheckResult:
        """Require the stable location column in the staged CSV."""
        with path.open(encoding="utf-8-sig", newline="") as source:
            fields = next(csv.reader([source.readline(65536)]), [])
        return rawvault.contracts.PostCheckResult(
            accepted="uniqueid"
            in {field.strip().casefold() for field in fields}
        )


ADAPTER = Adapter()
