"""Capture exact legal pages and compare visible wording between snapshots."""

import datetime
import hashlib
import html.parser
import os
import re
from typing import Literal

import pydantic

import rawvault.alerts
import rawvault.config
import rawvault.ledger
import rawvault.net
import rawvault.provenance_http
import rawvault.storage.provenance as provenance

ChangeStatus = Literal[
    "initial", "unchanged", "markup_only", "content_changed", "fetch_failed"
]
MAX_BYTES = 5_000_000


class Snapshot(pydantic.BaseModel):
    """One immutable observation of a configured publisher legal page."""

    model_config = pydantic.ConfigDict(strict=True, frozen=True, extra="forbid")

    schema_version: Literal[1] = 1
    feed_id: str
    license_id: str
    url: str
    final_url: str | None = None
    fetched_at_utc: str
    http_status: int | None = None
    content_type: str | None = None
    etag: str | None = None
    last_modified: str | None = None
    byte_size: int = 0
    raw_sha256: str | None = None
    normalized_text_sha256: str | None = None
    previous_raw_sha256: str | None = None
    previous_normalized_text_sha256: str | None = None
    blob_key: str | None = None
    change_status: ChangeStatus
    error: str | None = None


class _VisibleText(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.hidden = 0
        self.text: list[str] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        """Skip code and treat visible block boundaries as whitespace."""
        if tag in {"script", "style", "template"}:
            self.hidden += 1
        elif not self.hidden and tag in {
            "br",
            "div",
            "p",
            "li",
            "tr",
            "td",
            "section",
            "header",
            "footer",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
        }:
            self.text.append(" ")

    def handle_endtag(self, tag: str) -> None:
        """Resume visible text after a hidden element."""
        if self.hidden and tag in {"script", "style", "template"}:
            self.hidden -= 1
        elif not self.hidden:
            self.handle_starttag(tag, [])

    def handle_data(self, data: str) -> None:
        """Collect visible text without attributes or comments."""
        if not self.hidden:
            self.text.append(data)


def normalized_sha256(body: bytes, content_type: str) -> str:
    """Hash visible HTML wording or exact bytes for non-HTML media."""
    if content_type == "text/html" or rawvault.net.looks_like_html(body[:4096]):
        parser = _VisibleText()
        parser.feed(body.decode("utf-8", errors="replace"))
        parser.close()
        body = " ".join("".join(parser.text).split()).encode()
    return hashlib.sha256(body).hexdigest()


def key_prefix(feed_id: str, url: str) -> str:
    """Name one publisher URL's independent observation series."""
    return (
        f"provenance/licenses/{feed_id}/"
        f"{hashlib.sha256(url.encode()).hexdigest()[:12]}/"
    )


def read_snapshot(store: provenance.Store, key: str) -> Snapshot:
    """Validate a stored snapshot against its canonical content and key."""
    payload = store.read(key, 30_000)
    try:
        record = Snapshot.model_validate_json(payload)
        instant = rawvault.ledger.parse_time(record.fetched_at_utc)
        prefix = key_prefix(record.feed_id, record.url)
    except ValueError:
        raise ValueError("Invalid immutable license snapshot") from None
    if key != prefix + instant.strftime(
        "%Y-%m-%dT%H%M%SZ"
    ) + ".json" or payload != provenance.canonical_bytes(record.model_dump()):
        raise ValueError("License snapshot does not match its key")
    return record


def _metadata(value: str | None) -> str | None:
    if value is not None and len(value) <= 300:
        return rawvault.alerts.redact(value)
    return None


def _capture_time() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC).replace(microsecond=0)


def _snapshot(
    store: provenance.Store,
    feed: rawvault.config.FeedConfig,
    url: str,
    client: rawvault.net.ScopedHttpClient,
    *,
    dry_run: bool,
) -> tuple[str, Snapshot]:
    prefix = key_prefix(feed.feed_id, url)
    previous = None
    for key in reversed(store.keys(prefix)):
        candidate = read_snapshot(store, key)
        if candidate.change_status != "fetch_failed":
            previous = candidate
            break
    fetched = _capture_time()
    key = prefix + fetched.strftime("%Y-%m-%dT%H%M%SZ") + ".json"
    common = Snapshot(
        feed_id=feed.feed_id,
        license_id=feed.license_id or feed.license,
        url=url,
        fetched_at_utc=fetched.isoformat(),
        previous_raw_sha256=previous.raw_sha256 if previous else None,
        previous_normalized_text_sha256=(
            previous.normalized_text_sha256 if previous else None
        ),
        change_status="fetch_failed",
    )
    try:
        with client.open(url, html_index=True) as response:
            body = rawvault.provenance_http.read(response, MAX_BYTES)
            if not body or rawvault.net.html_block_reason(body[:8192]):
                raise rawvault.net.NetworkError(
                    "Empty or blocked license document", status=200
                )
            mime = (
                response.headers.get("Content-Type", "").split(";")[0].lower()
            )
            if re.fullmatch(r"[a-z0-9.+-]+/[a-z0-9.+-]+", mime) is None:
                mime = "application/octet-stream"
            final_url = rawvault.net.redact_url(str(response.url))
            etag = _metadata(response.headers.get("ETag"))
            modified = _metadata(response.headers.get("Last-Modified"))
    except rawvault.net.NetworkError as error:
        return key, common.model_copy(
            update={
                "http_status": error.status,
                "error": rawvault.alerts.redact(str(error)),
            }
        )
    raw = hashlib.sha256(body).hexdigest()
    normalized = normalized_sha256(body, mime)
    status: ChangeStatus = "initial"
    if previous:
        if raw == previous.raw_sha256:
            status = "unchanged"
        elif normalized == previous.normalized_text_sha256:
            status = "markup_only"
        else:
            status = "content_changed"
    return key, common.model_copy(
        update={
            "final_url": final_url,
            "http_status": 200,
            "content_type": mime,
            "etag": etag,
            "last_modified": modified,
            "byte_size": len(body),
            "raw_sha256": raw,
            "normalized_text_sha256": normalized,
            "blob_key": None if dry_run else store.put_blob_once(body),
            "change_status": status,
        }
    )


def capture(
    store: provenance.Store,
    feeds: tuple[rawvault.config.FeedConfig, ...],
    settings: rawvault.config.Settings,
    *,
    dry_run: bool = False,
) -> tuple[list[tuple[str, Snapshot]], bool]:
    """Capture all configured URLs and aggregate review and failure states.

    HTTP 403 and 404 are expected public-access failures. Other network
    errors fail the run after all enabled and eligible feeds are attempted.
    Storage or integrity failures abort immediately.
    """
    results: list[tuple[str, Snapshot]] = []
    changes: list[str] = []
    failed = False
    for feed in feeds:
        if not feed.license_urls:
            continue
        with rawvault.provenance_http.client(
            settings, feed.license_urls[0], feed.license_allowed_hosts
        ) as client:
            for url in feed.license_urls:
                key, record = _snapshot(
                    store, feed, url, client, dry_run=dry_run
                )
                if not dry_run:
                    store.put_provenance_record(
                        key, provenance.canonical_bytes(record.model_dump())
                    )
                results.append((key, record))
                if record.change_status == "content_changed":
                    changes.append(f"{feed.feed_id} {url}")
                if (
                    record.change_status == "fetch_failed"
                    and record.http_status not in {403, 404}
                    and feed.is_enabled(os.environ)
                    and not feed.license_review_required
                ):
                    failed = True
    if changes and not dry_run:
        rawvault.alerts.notify(
            "License wording review requested\n" + "\n".join(changes),
            urgent=False,
            review=True,
            run_url=rawvault.alerts.current_actions_url(),
        )
    return results, failed
