"""Discover the selected England and Wales public charity register tables."""

import pathlib
import re
import zipfile

import rawvault.contracts
import rawvault.discovery

_TABLE = re.compile(r"[a-z][a-z0-9_]*")
_JSON_ZIP = re.compile(
    r"(?:^|/)data/json/publicextract\.([a-z][a-z0-9_]*)\.zip(?:[?#].*)?$",
    re.IGNORECASE,
)


class CharityCommissionAdapter:
    """Select explicitly configured daily JSON tables."""

    def discover(
        self, ctx: rawvault.contracts.FeedContext
    ) -> tuple[rawvault.contracts.FetchTarget, ...]:
        """Return requested tables and fail if the index omits any of them."""
        requested = tuple(
            rawvault.discovery.text(table)
            for table in rawvault.discovery.items(
                ctx.config.options.get("tables")
            )
        )
        if not requested or any(not _TABLE.fullmatch(t) for t in requested):
            raise ValueError("Invalid charity register table allowlist")
        if len(set(requested)) != len(requested):
            raise ValueError("Duplicate charity register table in allowlist")
        base = ctx.config.discovery_url
        urls: dict[str, str] = {}
        for link in rawvault.discovery.links(ctx.get_text(base)):
            match = _JSON_ZIP.search(link.href)
            if match is not None and (table := match[1].lower()) in requested:
                url = ctx.join_url(base, link.href)
                if table in urls and urls[table] != url:
                    raise ValueError("Ambiguous charity register table link")
                urls[table] = url
        if set(urls) != set(requested):
            raise ValueError("A requested charity register table is missing")
        return tuple(
            rawvault.contracts.FetchTarget(table, urls[table], "zip")
            for table in requested
        )

    def resolve(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
    ) -> rawvault.contracts.ResolvedDownload:
        """Use the selected JSON ZIP link."""
        return rawvault.contracts.ResolvedDownload(target.url)

    def post_check(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
        path: pathlib.Path,
    ) -> rawvault.contracts.PostCheckResult:
        """Require a JSON member in the validated ZIP without extracting it."""
        with zipfile.ZipFile(path) as archive:
            if any(
                name.lower().endswith(".json") for name in archive.namelist()
            ):
                return rawvault.contracts.PostCheckResult()
        return rawvault.contracts.PostCheckResult(
            accepted=False, reason="JSON member missing from register archive"
        )


ADAPTER = CharityCommissionAdapter()
