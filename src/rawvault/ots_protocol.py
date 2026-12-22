"""Implement scoped OpenTimestamps exchanges using its standard codec."""

import dataclasses
import datetime
import hashlib
import hmac
import re
from collections.abc import Iterator
from typing import cast

import opentimestamps.core.notary as notary  # type: ignore[import-untyped]
import opentimestamps.core.op as op  # type: ignore[import-untyped]
import opentimestamps.core.serialize as codec  # type: ignore[import-untyped]
import opentimestamps.core.timestamp as ots  # type: ignore[import-untyped]

import rawvault.config
import rawvault.net
import rawvault.provenance_http

RESPONSE_LIMIT = 100_000
PROOF_LIMIT = 210_000
DEFAULT_CALENDARS = (
    "https://a.pool.opentimestamps.org",
    "https://b.pool.opentimestamps.org",
    "https://a.pool.eternitywall.com",
)
ISSUER_HOSTS = (
    "alice.btc.calendar.opentimestamps.org",
    "bob.btc.calendar.opentimestamps.org",
    "finney.calendar.eternitywall.com",
)


class ProofError(ValueError):
    """Identify a malformed or mismatched proof without leaking peer data."""


@dataclasses.dataclass(frozen=True)
class Block:
    """Record the independent header check and its source."""

    bitcoin_block_height: int
    bitcoin_block_hash: str
    bitcoin_block_time_utc: str
    verification_source: str
    verified_at_utc: str


def endpoint(url: str) -> str:
    """Check a public calendar or verifier base URL."""
    rawvault.config.provenance_host(url)
    if "?" in url:
        raise ValueError("Provenance service base URL cannot include a query")
    return url.rstrip("/")


def calendar_urls(value: str) -> tuple[str, ...]:
    """Parse distinct explicitly selected HTTPS calendar base URLs."""
    urls = tuple(
        dict.fromkeys(endpoint(url.strip()) for url in value.split(","))
    )
    if len(urls) > 8:
        raise ValueError("At most eight OTS calendars can be configured")
    return urls


def _attestations(tree: ots.Timestamp) -> Iterator[tuple[bytes, object]]:
    return cast(Iterator[tuple[bytes, object]], tree.all_attestations())


def _parse(body: bytes, digest: bytes) -> ots.Timestamp:
    try:
        stream = codec.BytesDeserializationContext(body)
        tree = cast(ots.Timestamp, ots.Timestamp.deserialize(stream, digest))
        stream.assert_eof()
    except (
        codec.DeserializationError,
        ValueError,
        TypeError,
        IndexError,
        OverflowError,
        RecursionError,
    ):
        raise ProofError("Invalid OpenTimestamps calendar payload") from None
    return tree


def _serialize(tree: ots.Timestamp) -> bytes:
    ctx = codec.BytesSerializationContext()
    ots.DetachedTimestampFile(op.OpSHA256(), tree).serialize(ctx)
    payload = cast(bytes, ctx.getbytes())
    if len(payload) > PROOF_LIMIT:
        raise ProofError("Detached OpenTimestamps proof exceeds byte limit")
    return payload


def parse_receipt(payload: bytes, digest: bytes) -> ots.Timestamp:
    """Decode a standard detached SHA-256 proof bound to this manifest."""
    try:
        ctx = codec.BytesDeserializationContext(payload)
        detached = ots.DetachedTimestampFile.deserialize(ctx)
    except (
        codec.DeserializationError,
        ValueError,
        TypeError,
        IndexError,
        OverflowError,
        RecursionError,
    ):
        raise ProofError("Invalid detached OpenTimestamps proof") from None
    if detached.file_hash_op != op.OpSHA256() or detached.file_digest != digest:
        raise ProofError("Detached OpenTimestamps proof has a different digest")
    return cast(ots.Timestamp, detached.timestamp)


def bitcoin_attestations(tree: ots.Timestamp) -> tuple[tuple[int, bytes], ...]:
    """Extract the Bitcoin heights and recomputed commitments."""
    return tuple(
        sorted(
            {
                (cast(int, attestation.height), message)
                for message, attestation in _attestations(tree)
                if isinstance(attestation, notary.BitcoinBlockHeaderAttestation)
                and len(message) == 32
            }
        )
    )


class Calendars:
    """Submit digest-only commitments and query approved calendar issuers."""

    def __init__(
        self,
        settings: rawvault.config.Settings,
        urls: tuple[str, ...],
        issuers: tuple[str, ...] = (),
    ) -> None:
        """Set separate transport settings and exact calendar hosts."""
        self.settings = settings.model_copy(
            update={
                "connect_timeout": 8.0,
                "read_timeout": 15.0,
                "max_attempts": 2,
                "max_retry_after": 15.0,
            }
        )
        self.urls = urls
        self.hosts = tuple(
            sorted(
                {
                    *(rawvault.config.provenance_host(url) for url in urls),
                    *ISSUER_HOSTS,
                    *issuers,
                }
            )
        )
        if not all(map(rawvault.config.public_hostname, self.hosts)):
            raise ValueError("Invalid OpenTimestamps issuer allowlist")

    def _approved(self, url: str) -> str:
        base = endpoint(url)
        if rawvault.config.provenance_host(base) not in self.hosts:
            raise ProofError("OpenTimestamps issuer is outside its allowlist")
        return base

    def _exchange(self, url: str, *, digest: bytes | None = None) -> bytes:
        self._approved(url)
        with rawvault.provenance_http.client(
            self.settings, url, self.hosts
        ) as client:
            with client.open(
                url,
                method="GET" if digest is None else "POST",
                digest=digest,
                headers={"Accept": "application/vnd.opentimestamps.v1"},
            ) as response:
                return rawvault.provenance_http.read(response, RESPONSE_LIMIT)

    def submit(self, calendar: str, digest: bytes) -> bytes:
        """Return a detached proof containing an approved commitment."""
        tree = _parse(
            self._exchange(f"{calendar}/digest", digest=digest), digest
        )
        pending = tuple(
            cast(str, entry.uri)
            for _, entry in _attestations(tree)
            if isinstance(entry, notary.PendingAttestation)
        )
        if not pending:
            raise ProofError("Calendar returned no pending commitment")
        for uri in pending:
            self._approved(uri)
        return _serialize(tree)

    def upgrade(self, tree: ots.Timestamp) -> bytes | None:
        """Merge a Bitcoin-bearing update at its original pending node."""
        stack = [tree]
        while stack:
            node = stack.pop()
            stack.extend(node.ops.values())
            for notice in tuple(cast(set[object], node.attestations)):
                if not isinstance(notice, notary.PendingAttestation):
                    continue
                uri = self._approved(cast(str, notice.uri))
                commitment = cast(bytes, node.msg)
                try:
                    payload = self._exchange(
                        f"{uri}/timestamp/{commitment.hex()}"
                    )
                except rawvault.net.NetworkError as error:
                    if error.status == 404:
                        continue
                    raise
                addition = _parse(payload, commitment)
                if bitcoin_attestations(addition):
                    node.merge(addition)
                    return _serialize(tree)
        return None


def verify_block(
    settings: rawvault.config.Settings,
    source: str,
    height: int,
    merkle_root: bytes,
) -> Block:
    """Compare a commitment with an independently fetched Bitcoin header."""
    source = endpoint(source)
    host = rawvault.config.provenance_host(source)
    with rawvault.provenance_http.client(settings, source, (host,)) as client:
        with client.open(f"{source}/block-height/{height}") as response:
            block_hash = rawvault.provenance_http.read(response, 256).strip()
        if not re.fullmatch(rb"[a-f0-9]{64}", block_hash):
            raise ProofError("Invalid Bitcoin block hash response")
        with client.open(
            f"{source}/block/{block_hash.decode()}/header"
        ) as response:
            wire = rawvault.provenance_http.read(response, 256).strip()
    if not re.fullmatch(rb"[a-fA-F0-9]{160}", wire):
        raise ProofError("Invalid Bitcoin block header response")
    header = bytes.fromhex(wire.decode())
    calculated = hashlib.sha256(hashlib.sha256(header).digest()).digest()[::-1]
    if not hmac.compare_digest(calculated.hex().encode(), block_hash):
        raise ProofError("Bitcoin block header hash mismatch")
    if not hmac.compare_digest(header[36:68], merkle_root):
        raise ProofError("Bitcoin block header Merkle root mismatch")
    block_time = datetime.datetime.fromtimestamp(
        int.from_bytes(header[68:72], "little"), datetime.UTC
    )
    return Block(
        height,
        block_hash.decode(),
        block_time.isoformat(),
        source,
        datetime.datetime.now(datetime.UTC).isoformat(),
    )
