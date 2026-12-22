"""Shared scoped transport for provenance HTTP documents."""

import collections.abc

import httpx

import rawvault.config
import rawvault.net


def client(
    settings: rawvault.config.Settings,
    url: str,
    hosts: tuple[str, ...],
    *,
    transport: httpx.BaseTransport | None = None,
    resolve: collections.abc.Callable[[str], tuple[str, ...]] | None = None,
) -> rawvault.net.ScopedHttpClient:
    """Create a scope that cannot use any feed's credentials or suffixes."""
    feed = rawvault.config.FeedConfig(
        feed_id="provenance_http",
        discovery_url=url,
        allowed_hosts=hosts,
        pattern="direct_file",
        license="Public provenance metadata",
    )
    if resolve is not None:
        return rawvault.net.ScopedHttpClient(
            settings, feed, transport=transport, resolve=resolve
        )
    return rawvault.net.ScopedHttpClient(settings, feed, transport=transport)


def read(response: httpx.Response, limit: int) -> bytes:
    """Read exact response octets with a bound and length validation."""
    body = bytearray()
    length = response.headers.get("Content-Length")
    if length is not None and (
        len(length) > 19 or not length.isdecimal() or int(length) > limit
    ):
        raise rawvault.net.NetworkError(
            "Provenance response exceeds byte limit",
            status=response.status_code,
        )
    for chunk in rawvault.net.iter_identity_bytes(response, 65536):
        body.extend(chunk)
        if len(body) > limit:
            raise rawvault.net.NetworkError(
                "Provenance response exceeds byte limit",
                status=response.status_code,
            )
    if length is not None and len(body) != int(length):
        raise rawvault.net.NetworkError(
            "Provenance HTTP length mismatch", status=response.status_code
        )
    return bytes(body)
