"""Find the current SBA FOIA loan file and preserve its stated vintage."""

import pathlib
import re

import rawvault.contracts
import rawvault.discovery

_AS_OF = re.compile(r"\bas\s+of\s+(.+?)(?:\s+\(csv\))?$", re.IGNORECASE)


def _matches(title: str, prefix: str) -> bool:
    return " ".join(title.split()).casefold().startswith(prefix.casefold())


def _vintage(title: str) -> str:
    match = _AS_OF.search(title.strip())
    return match[1].strip() if match else ""


def _catalog_match(
    ctx: rawvault.contracts.FeedContext, url: str, prefix: str
) -> tuple[str, str] | None:
    try:
        package = rawvault.discovery.mapping(ctx.get_json(url))
        if package.get("success") is not True:
            return None
        result = rawvault.discovery.mapping(package.get("result"))
        resources = rawvault.discovery.items(result.get("resources"))
    except ValueError:
        return None
    for item in resources:
        row = rawvault.discovery.mapping(item)
        title, href, file_format = (
            row.get("name"),
            row.get("url"),
            row.get("format"),
        )
        if (
            isinstance(title, str)
            and isinstance(href, str)
            and isinstance(file_format, str)
            and file_format.casefold() == "csv"
            and _matches(title, prefix)
        ):
            return ctx.join_url(url, href), _vintage(title)
    return None


class SbaAdapter:
    """Discover one configured SBA release without bulk transfer."""

    def discover(
        self, ctx: rawvault.contracts.FeedContext
    ) -> tuple[rawvault.contracts.FetchTarget, ...]:
        """Use available catalog metadata followed by the dataset page."""
        prefix = rawvault.discovery.text(ctx.config.options.get("title_prefix"))
        key = rawvault.discovery.text(ctx.config.options.get("resource_id"))
        ckan_url = ctx.config.options.get("ckan_url")
        if isinstance(ckan_url, str) and ckan_url:
            match = _catalog_match(ctx, ckan_url, prefix)
            if match is not None:
                url, vintage = match
                return (
                    rawvault.contracts.FetchTarget(
                        key, url, "csv", vintage, skip_unchanged=True
                    ),
                )
        base = ctx.config.discovery_url
        for link in rawvault.discovery.links(ctx.get_text(base)):
            if _matches(link.text, prefix):
                target = rawvault.contracts.FetchTarget(
                    key,
                    ctx.join_url(base, link.href),
                    "csv",
                    _vintage(link.text),
                    skip_unchanged=True,
                )
                return (target,)
        return ()

    def resolve(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
    ) -> rawvault.contracts.ResolvedDownload:
        """Use the resource link from discovery."""
        return rawvault.contracts.ResolvedDownload(target.url)

    def post_check(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
        path: pathlib.Path,
    ) -> rawvault.contracts.PostCheckResult:
        """Retain the validated CSV as published."""
        return rawvault.contracts.PostCheckResult()


ADAPTER = SbaAdapter()
