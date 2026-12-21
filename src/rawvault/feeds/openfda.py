"""Discover allowlisted partitions from the openFDA bulk inventory."""

import pathlib
import re
from collections.abc import Iterable

import rawvault.contracts
import rawvault.discovery

_DATASET = re.compile(r"[a-z0-9_]+/[a-z0-9_]+")
_PARTITION = re.compile(r"[a-z0-9._-]+\.zip", re.IGNORECASE)


class Adapter:
    """Map the FDA inventory to stable dataset and partition identities."""

    def discover(
        self, ctx: rawvault.contracts.FeedContext
    ) -> Iterable[rawvault.contracts.FetchTarget]:
        """Yield only explicitly configured dataset partitions."""
        inventory = rawvault.discovery.mapping(
            ctx.get_json(ctx.config.discovery_url)
        )
        results = rawvault.discovery.mapping(inventory.get("results"))
        for value in rawvault.discovery.items(
            ctx.config.options.get("datasets")
        ):
            dataset = rawvault.discovery.text(value)
            if not _DATASET.fullmatch(dataset):
                raise ValueError("Invalid FDA dataset identifier")
            family, name = dataset.split("/", 1)
            datasets = rawvault.discovery.mapping(results.get(family))
            details = rawvault.discovery.mapping(datasets.get(name))
            version = rawvault.discovery.text(details.get("export_date"))
            partitions = rawvault.discovery.items(details.get("partitions"))
            if not partitions:
                raise ValueError("An allowlisted FDA dataset has no partitions")
            for item in partitions:
                partition = rawvault.discovery.mapping(item)
                url = rawvault.discovery.text(partition.get("file"))
                prefix = f"https://download.open.fda.gov/{dataset}/"
                if not url.startswith(prefix):
                    raise ValueError("Unexpected FDA partition location")
                relative = url.removeprefix(prefix).split("?", 1)[0]
                if any(
                    part in {"", ".", ".."} for part in relative.split("/")
                ) or not _PARTITION.fullmatch(relative.rsplit("/", 1)[-1]):
                    raise ValueError("Unexpected FDA partition filename")
                yield rawvault.contracts.FetchTarget(
                    resource_id=f"{dataset}/{relative}",
                    url=url,
                    format="zip",
                    upstream_version=version,
                )

    def resolve(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
    ) -> rawvault.contracts.ResolvedDownload:
        """Return the archive link for one selected partition."""
        return rawvault.contracts.ResolvedDownload(target.url)

    def post_check(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
        path: pathlib.Path,
    ) -> rawvault.contracts.PostCheckResult:
        """Use the core ZIP integrity and safety checks."""
        return rawvault.contracts.PostCheckResult()


ADAPTER = Adapter()
