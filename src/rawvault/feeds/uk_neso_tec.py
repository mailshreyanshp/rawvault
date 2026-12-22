"""Archive the Transmission Entry Capacity register published by NESO."""

import csv
import pathlib

import rawvault.contracts
import rawvault.discovery


def _result(payload: object) -> dict[str, object]:
    envelope = rawvault.discovery.mapping(payload)
    if envelope.get("success") is not True:
        raise ValueError("NESO CKAN metadata request failed")
    return rawvault.discovery.mapping(envelope.get("result"))


def _register(
    ctx: rawvault.contracts.FeedContext, resource_id: str
) -> rawvault.contracts.FetchTarget:
    url = ctx.config.discovery_url
    try:
        package = _result(ctx.get_json(url))
        resources = [
            rawvault.discovery.mapping(item)
            for item in rawvault.discovery.items(package.get("resources"))
        ]
        resource = next(item for item in resources if item["id"] == resource_id)
        locator = rawvault.discovery.text(resource.get("path"))
    except (StopIteration, KeyError, ValueError):
        url = rawvault.discovery.text(ctx.config.options.get("fallback_url"))
        resource = _result(ctx.get_json(url))
        locator = rawvault.discovery.text(resource.get("url"))
    if (
        resource.get("id") != resource_id
        or resource.get("format") != "CSV"
        or not locator.split("?", 1)[0].lower().endswith(".csv")
    ):
        raise ValueError("Unexpected NESO TEC resource")
    stamp = resource.get("last_modified")
    return rawvault.contracts.FetchTarget(
        resource_id="tec_register",
        url=ctx.join_url(url, locator),
        format="csv",
        upstream_version=stamp if isinstance(stamp, str) else "",
        skip_unchanged=True,
        tags=ctx.config.tags,
    )


class Adapter:
    """Resolve the current CSV from its stable CKAN resource identity."""

    def discover(
        self, ctx: rawvault.contracts.FeedContext
    ) -> tuple[rawvault.contracts.FetchTarget, ...]:
        """Use the package inventory and its authoritative resource fallback."""
        resource_id = rawvault.discovery.text(ctx.config.options["resource_id"])
        return (_register(ctx, resource_id),)

    def resolve(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
    ) -> rawvault.contracts.ResolvedDownload:
        """Start from CKAN and let the scoped client follow the CDN redirect."""
        return rawvault.contracts.ResolvedDownload(target.url)

    def post_check(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
        path: pathlib.Path,
    ) -> rawvault.contracts.PostCheckResult:
        """Require both project keys, including the current Project ID label."""
        with path.open(encoding="utf-8-sig", newline="") as source:
            fields = next(csv.reader([source.readline(65536)]), [])
        names = {" ".join(field.lower().split()) for field in fields}
        return rawvault.contracts.PostCheckResult(
            accepted="project number" in names
            and bool(
                names & {"project id", "projectid", "unique project identifier"}
            )
        )


ADAPTER = Adapter()
