"""Discover and resolve ACRA corporate-entity CSV partitions."""

import csv
import datetime
import pathlib
import re
import string
from collections.abc import Mapping

import rawvault.contracts
import rawvault.discovery

_DATASET_API = "https://api-open.data.gov.sg/v1/public/api/datasets/"
_PARTITIONS = (*string.ascii_uppercase, "Others")
_TITLE = re.compile(
    r"ACRA Information on Corporate Entities \('([A-Z]|Others)'\)"
)
_DATASET_ID = re.compile(r"d_[0-9a-f]{32}")
_SIGNED_ORIGIN = (
    "https://s3.ap-southeast-1.amazonaws.com/"
    "table-downloads-ingest.data.gov.sg/"
)
_READY = "DOWNLOAD_SUCCESS"
_PENDING = frozenset(
    {"DOWNLOAD_PENDING", "DOWNLOAD_IN_PROGRESS", "DOWNLOAD_PROCESSING"}
)


def _headers(ctx: rawvault.contracts.FeedContext) -> Mapping[str, str] | None:
    key = ctx.env("DATA_GOV_SG_API_KEY")
    return {"X-API-Key": key} if key else None


def _data(payload: object) -> dict[str, object]:
    message = rawvault.discovery.mapping(payload)
    if message.get("code") != 0:
        raise ValueError("data.gov.sg reported an API error")
    return rawvault.discovery.mapping(message.get("data"))


def _dataset_target(
    payload: object,
) -> tuple[str, rawvault.contracts.FetchTarget]:
    dataset = rawvault.discovery.mapping(payload)
    title = rawvault.discovery.text(dataset.get("name"))
    partition = _TITLE.fullmatch(title)
    dataset_id = rawvault.discovery.text(dataset.get("datasetId"))
    if (
        partition is None
        or not _DATASET_ID.fullmatch(dataset_id)
        or dataset.get("format") != "CSV"
    ):
        raise ValueError("Unexpected ACRA collection partition")
    updated = rawvault.discovery.text(dataset.get("lastUpdatedAt"))
    if datetime.datetime.fromisoformat(updated).tzinfo is None:
        raise ValueError("ACRA update timestamp lacks a timezone")
    name = partition[1]
    return name, rawvault.contracts.FetchTarget(
        f"partition/{name.lower()}",
        f"{_DATASET_API}{dataset_id}",
        "csv",
        upstream_version=updated,
        skip_unchanged=True,
    )


class AcraAdapter:
    """Track per-partition updates and short-lived ACRA download tickets."""

    def discover(
        self, ctx: rawvault.contracts.FeedContext
    ) -> tuple[rawvault.contracts.FetchTarget, ...]:
        """Require exactly the expected A-Z and Others CSV partitions."""
        data = _data(
            ctx.get_json(ctx.config.discovery_url, headers=_headers(ctx))
        )
        partitions: dict[str, rawvault.contracts.FetchTarget] = {}
        for payload in rawvault.discovery.items(data.get("datasetMetadata")):
            partition, target = _dataset_target(payload)
            if partition in partitions:
                raise ValueError("ACRA collection repeats a partition")
            partitions[partition] = target
        if set(_PARTITIONS) != partitions.keys():
            raise ValueError("ACRA collection lacks an expected CSV partition")
        return tuple(partitions[name] for name in _PARTITIONS)

    def resolve(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
    ) -> rawvault.contracts.ResolvedDownload:
        """Initiate and poll publication without forwarding the API key."""
        headers = _headers(ctx)
        _data(ctx.get_json(f"{target.url}/initiate-download", headers=headers))
        for _ in range(4):
            ticket = _data(
                ctx.get_json(f"{target.url}/poll-download", headers=headers)
            )
            status = rawvault.discovery.text(ticket.get("status"))
            if status == _READY:
                url = rawvault.discovery.text(ticket.get("url"))
                if not url.startswith(_SIGNED_ORIGIN) or "?" not in url:
                    raise ValueError("Unexpected ACRA signed download location")
                return rawvault.contracts.ResolvedDownload(url)
            if status not in _PENDING:
                raise ValueError("ACRA publisher could not prepare the CSV")
        raise ValueError("ACRA CSV polling budget exhausted")

    def post_check(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
        path: pathlib.Path,
    ) -> rawvault.contracts.PostCheckResult:
        """Require the Unique Entity Number column in a staged partition."""
        with path.open(encoding="utf-8-sig", newline="") as source:
            header = next(csv.reader([source.readline(65536)]), [])
        return rawvault.contracts.PostCheckResult(
            accepted="uen" in {field.casefold() for field in header}
        )


ADAPTER = AcraAdapter()
