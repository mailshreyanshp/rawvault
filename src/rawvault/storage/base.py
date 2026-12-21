"""Contracts and integrity helpers for immutable object stores."""

import hashlib
import pathlib
import re
from typing import Protocol

CHUNK_SIZE = 1024 * 1024
SHA256_RE = re.compile(r"[0-9a-f]{64}")


class IntegrityError(ValueError):
    """An object's bytes disagree with its archive identity."""


def blob_key(sha256: str) -> str:
    """Return the only valid location for a SHA-256 blob."""
    if not SHA256_RE.fullmatch(sha256):
        raise IntegrityError("invalid SHA-256 digest")
    return f"blobs/sha256/{sha256[:2]}/{sha256[2:4]}/{sha256}"


def key_path(key: str) -> pathlib.PurePosixPath:
    """Validate a portable object key before use as a filesystem path."""
    parts = key.split("/")
    if any(
        part in {".", ".."} or not re.fullmatch(r"[a-zA-Z0-9_.=-]+", part)
        for part in parts
    ):
        raise IntegrityError("invalid archive object key")
    return pathlib.PurePosixPath(key)


class _ByteReader(Protocol):
    def read(self, size: int, /) -> bytes: ...


def hash_stream(stream: _ByteReader) -> tuple[str, int]:
    """Read a stream in bounded chunks and return its hash and size."""
    digest = hashlib.sha256()
    size = 0
    while chunk := stream.read(CHUNK_SIZE):
        digest.update(chunk)
        size += len(chunk)
    return digest.hexdigest(), size


def hash_file(path: pathlib.Path) -> tuple[str, int]:
    """Return SHA-256 and byte count for a file."""
    with path.open("rb") as stream:
        return hash_stream(stream)


class StorageBackend(Protocol):
    """Read and publish validated content-addressed objects."""

    def put_file(self, path: pathlib.Path, sha256: str, size: int) -> str:
        """Publish a verified blob and return its key."""

    def verify(
        self, key: str, sha256: str, size: int, *, full_hash: bool = False
    ) -> bool:
        """Check whether an immutable object matches its identity."""

    def fetch_file(self, key: str, destination: pathlib.Path) -> None:
        """Copy an object into caller-owned temporary storage."""
