"""Archive the official CMS civil monetary penalty notice list."""

import pathlib

import rawvault.contracts


def _notice_table(document: str) -> bool:
    normalized = " ".join(document.casefold().split())
    return (
        all(
            label in normalized
            for label in (
                "date action taken",
                "hospital name",
                "effective date",
            )
        )
        and "<table" in normalized
    )


class Adapter:
    """Capture the CMS list as published without following notice links."""

    def discover(
        self, ctx: rawvault.contracts.FeedContext
    ) -> tuple[rawvault.contracts.FetchTarget, ...]:
        """Require the enforcement table when probing the official page."""
        url = ctx.config.discovery_url
        if not _notice_table(ctx.get_text(url)):
            raise ValueError("CMS penalty table was not found")
        return (rawvault.contracts.FetchTarget("cmp_list", url, "html"),)

    def resolve(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
    ) -> rawvault.contracts.ResolvedDownload:
        """Use the official list URL without visiting linked assets."""
        return rawvault.contracts.ResolvedDownload(target.url)

    def post_check(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
        path: pathlib.Path,
    ) -> rawvault.contracts.PostCheckResult:
        """Confirm the staged page contains the official enforcement table."""
        with path.open(encoding="utf-8-sig") as source:
            return rawvault.contracts.PostCheckResult(
                accepted=_notice_table(source.read(524288))
            )


ADAPTER = Adapter()
