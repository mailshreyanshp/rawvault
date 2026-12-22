"""Archive the current California WARN workbook from the state index."""

import pathlib
import zipfile

import rawvault.contracts
import rawvault.discovery


class Adapter:
    """Resolve the current labeled XLSX without selecting historical PDFs."""

    def discover(
        self, ctx: rawvault.contracts.FeedContext
    ) -> tuple[rawvault.contracts.FetchTarget, ...]:
        """Resolve one current workbook, allowing dated filenames to rotate."""
        url = ctx.config.discovery_url
        links = rawvault.discovery.publisher_links(ctx.get_text(url), url)
        candidates = {
            link.href
            for link in links
            if link.text.casefold().startswith("latest warn report")
            and link.href.casefold().endswith(".xlsx")
        }
        if len(candidates) != 1:
            raise ValueError("Expected one current California WARN workbook")
        return (
            rawvault.contracts.FetchTarget(
                "current_workbook",
                candidates.pop(),
                "zip",
                tags=("xlsx",),
                check_robots=True,
            ),
        )

    def resolve(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
    ) -> rawvault.contracts.ResolvedDownload:
        """Use the publisher's original Office archive."""
        return rawvault.contracts.ResolvedDownload(target.url)

    def post_check(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
        path: pathlib.Path,
    ) -> rawvault.contracts.PostCheckResult:
        """Require Office workbook members without rewriting them."""
        with zipfile.ZipFile(path) as workbook:
            accepted = {"[Content_Types].xml", "xl/workbook.xml"}.issubset(
                workbook.namelist()
            )
        return rawvault.contracts.PostCheckResult(
            accepted=accepted, expect_size_drop=True
        )


ADAPTER = Adapter()
