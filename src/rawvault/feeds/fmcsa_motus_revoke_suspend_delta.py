"""Preserve the original Motus Complete RevokeSuspend daily difference CSV."""

import csv
import pathlib

import rawvault.contracts
import rawvault.discovery

_REQUIRED_FIELDS = frozenset(
    {"docket_number", "order1_type_desc", "usdot_number"}
)


class Adapter:
    """Use the portal's row publication timestamp before exporting."""

    def discover(
        self, ctx: rawvault.contracts.FeedContext
    ) -> tuple[rawvault.contracts.FetchTarget, ...]:
        """Require the configured dataset identity and row revision."""
        view = rawvault.discovery.mapping(
            ctx.get_json(ctx.config.discovery_url)
        )
        version = view.get("rowsUpdatedAt")
        if (
            view.get("id") != "7ig2-b7mq"
            or type(version) is not int
            or version < 1
        ):
            raise ValueError("Invalid Socrata row-publication metadata")
        export = rawvault.discovery.text(ctx.config.options["export_url"])
        return (
            rawvault.contracts.FetchTarget(
                "export",
                export,
                "csv",
                upstream_version=str(version),
                skip_unchanged=True,
                check_robots=True,
            ),
        )

    def resolve(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
    ) -> rawvault.contracts.ResolvedDownload:
        """Use the publisher CSV export unchanged."""
        return rawvault.contracts.ResolvedDownload(target.url)

    def post_check(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
        path: pathlib.Path,
    ) -> rawvault.contracts.PostCheckResult:
        """Check column names without reading or logging data rows."""
        with path.open(encoding="utf-8-sig", newline="") as source:
            fields = next(csv.reader([source.readline(65536)]), [])
        return rawvault.contracts.PostCheckResult(
            accepted=_REQUIRED_FIELDS.issubset(
                field.strip().casefold() for field in fields
            ),
            expect_size_drop=True,
        )


ADAPTER = Adapter()
