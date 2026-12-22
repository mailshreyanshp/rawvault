"""Archive a rolling window of GIE storage and LNG data pages."""

import datetime
import json
import pathlib
from collections.abc import Iterator

import rawvault.contracts
import rawvault.discovery

_MAX_PAGES = 100


def _headers(ctx: rawvault.contracts.FeedContext) -> dict[str, str]:
    key = ctx.env("GIE_API_KEY")
    if not key:
        raise ValueError("GIE requires an API key")
    return {"x-key": key}


def _data(
    document: object, start: datetime.date, end: datetime.date
) -> tuple[object, ...]:
    page = rawvault.discovery.mapping(document)
    if page.get("error"):
        raise ValueError("GIE returned an API error")
    data = rawvault.discovery.items(page.get("data"))
    for entry in data:
        row = rawvault.discovery.mapping(entry)
        gas_day = datetime.date.fromisoformat(
            rawvault.discovery.text(row.get("gasDayStart"))
        )
        if not start <= gas_day <= end:
            raise ValueError("GIE response contains an out-of-window gas day")
    return data


class Adapter:
    """Read dated AGSI and ALSI data while leaving IIP outage notices out."""

    def discover(
        self, ctx: rawvault.contracts.FeedContext
    ) -> Iterator[rawvault.contracts.FetchTarget]:
        """Use response page counts for a bounded 30-day replay window."""
        now = datetime.datetime.now(datetime.UTC).date()
        start = now - datetime.timedelta(days=29)
        alsi = rawvault.discovery.text(ctx.config.options["alsi_url"])
        headers = _headers(ctx)
        for name, endpoint in (
            ("agsi", ctx.config.discovery_url),
            ("alsi", alsi),
        ):
            base = f"{endpoint}?from={start}&to={now}&size=300"
            first = rawvault.discovery.mapping(
                ctx.get_json(f"{base}&page=1", headers=headers)
            )
            pages = first.get("last_page")
            if type(pages) is not int or not 1 <= pages <= _MAX_PAGES:
                raise ValueError("Invalid GIE page count")
            if not _data(first, start, now):
                raise ValueError("Empty GIE discovery page")
            for page in range(1, pages + 1):
                yield rawvault.contracts.FetchTarget(
                    f"{name}/page-{page}",
                    f"{base}&page={page}",
                    "json",
                    upstream_version=f"{start}/{now}",
                    tags=ctx.config.tags,
                )

    def resolve(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
    ) -> rawvault.contracts.ResolvedDownload:
        """Attach the API key in a header for the scoped data URL."""
        return rawvault.contracts.ResolvedDownload(target.url, _headers(ctx))

    def post_check(
        self,
        ctx: rawvault.contracts.FeedContext,
        target: rawvault.contracts.FetchTarget,
        path: pathlib.Path,
    ) -> rawvault.contracts.PostCheckResult:
        """Reject successful HTTP responses that contain an API error."""
        start, end = map(
            datetime.date.fromisoformat, target.upstream_version.split("/")
        )
        with path.open(encoding="utf-8") as source:
            data = _data(json.load(source), start, end)
        return rawvault.contracts.PostCheckResult(accepted=bool(data))


ADAPTER = Adapter()
