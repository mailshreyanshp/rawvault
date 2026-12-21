"""Discover the FSA's English-language bulk and local-authority files."""

import csv
import pathlib
import re

import rawvault.contracts
import rawvault.discovery

_BULK_LABEL = "all local authorities (english language)"
_AUTHORITY_FILE = re.compile(
    r"/FHRS([0-9]+)en-GB\.xml(?:\?[^#]*)?$", re.IGNORECASE
)
_CSV_FIELDS = frozenset({"fhrsid", "localauthoritybusinessid"})


class FhrsAdapter:
    """Select the publisher's listed UK food hygiene export."""

    def discover(
        self, ctx: rawvault.contracts.FeedContext
    ) -> tuple[rawvault.contracts.FetchTarget, ...]:
        """Select the bulk CSV or every specified local-authority XML."""
        url = ctx.config.discovery_url
        links = rawvault.discovery.links(ctx.get_text(url))
        requested = rawvault.discovery.items(
            ctx.config.options.get("authority_codes", ())
        )
        if not requested:
            candidates = {
                link.href
                for link in links
                if link.text.casefold() == _BULK_LABEL
                and link.href.split("?", 1)[0].lower().endswith(".csv")
            }
            if len(candidates) != 1:
                raise ValueError("Expected one English-language FHRS bulk CSV")
            return (
                rawvault.contracts.FetchTarget(
                    "all_authorities",
                    ctx.join_url(url, next(iter(candidates))),
                    "csv",
                ),
            )
        codes = {rawvault.discovery.text(value) for value in requested}
        if any(re.fullmatch(r"[0-9]+", code) is None for code in codes):
            raise ValueError("FHRS authority codes must be numeric strings")
        selected: dict[str, str] = {}
        for link in links:
            match = _AUTHORITY_FILE.search(link.href)
            if match is None or match[1] not in codes:
                continue
            download = ctx.join_url(url, link.href)
            previous = selected.setdefault(match[1], download)
            if previous != download:
                raise ValueError(
                    "Ambiguous English-language FHRS authority XML"
                )
        if codes != selected.keys():
            raise ValueError(
                "An English-language FHRS authority XML is missing"
            )
        return tuple(
            rawvault.contracts.FetchTarget(
                f"authority/{code}", download, "xml", max_bytes=67_108_864
            )
            for code, download in sorted(selected.items())
        )

    def resolve(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
    ) -> rawvault.contracts.ResolvedDownload:
        """Use the current link advertised by the FSA."""
        return rawvault.contracts.ResolvedDownload(target.url)

    def post_check(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
        path: pathlib.Path,
    ) -> rawvault.contracts.PostCheckResult:
        """Require the expected schema for the selected export."""
        if target.format == "xml":
            with path.open("rb") as source:
                accepted = b"<FHRSEstablishment" in source.read(4096)
            return rawvault.contracts.PostCheckResult(accepted=accepted)
        with path.open(encoding="utf-8-sig", newline="") as source:
            header = next(csv.reader([source.readline(65536)]), [])
        return rawvault.contracts.PostCheckResult(
            accepted=_CSV_FIELDS.issubset(
                {field.casefold() for field in header}
            )
        )


ADAPTER = FhrsAdapter()
