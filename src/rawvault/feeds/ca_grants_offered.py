"""Read the California State Library's grants-offered CSV metadata."""

import pathlib

import rawvault.contracts
import rawvault.discovery


class Adapter:
    """Resolve the published CKAN resource and preserve its vintage."""

    def discover(
        self, ctx: rawvault.contracts.FeedContext
    ) -> tuple[rawvault.contracts.FetchTarget, ...]:
        """Select the authoritative CSV, with the public portal as fallback."""
        try:
            target = _target(ctx, ctx.config.discovery_url)
        except ValueError:
            fallback = ctx.config.options.get("fallback_url")
            if not isinstance(fallback, str):
                raise
            target = _target(ctx, fallback)
        return (target,)

    def resolve(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
    ) -> rawvault.contracts.ResolvedDownload:
        """Return the publisher's scoped bulk URL."""
        return rawvault.contracts.ResolvedDownload(target.url)

    def post_check(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
        path: pathlib.Path,
    ) -> rawvault.contracts.PostCheckResult:
        """Use the core CSV validation result."""
        return rawvault.contracts.PostCheckResult()


def _target(
    ctx: rawvault.contracts.FeedContext, metadata_url: str
) -> rawvault.contracts.FetchTarget:
    document = rawvault.discovery.mapping(ctx.get_json(metadata_url))
    if document.get("success") is not True:
        raise ValueError("CKAN did not return a successful resource result")
    resource = rawvault.discovery.mapping(document.get("result"))
    format_name = rawvault.discovery.text(resource.get("format")).lower()
    if format_name != "csv":
        raise ValueError("Grants resource is no longer published as CSV")
    vintage = resource.get("last_modified")
    return rawvault.contracts.FetchTarget(
        resource_id="grants_offered",
        url=ctx.join_url(
            metadata_url, rawvault.discovery.text(resource.get("url"))
        ),
        format="csv",
        upstream_version=vintage if isinstance(vintage, str) else "",
        skip_unchanged=True,
    )


ADAPTER = Adapter()
