"""Replicate validated primary objects with durable verification receipts."""

import json
import pathlib
import tempfile

import rawvault.storage.base as base
import rawvault.storage.local as local


def replicate(
    primary: base.StorageBackend,
    mirror: base.StorageBackend,
    root: pathlib.Path,
    sha256: str,
    size: int,
) -> bool:
    """Stage a checked copy and mark replicated only after full verification."""
    key = base.blob_key(sha256)
    staging = root / "staging"
    staging.mkdir(parents=True, exist_ok=True)
    if not mirror.verify(key, sha256, size, full_hash=True):
        with tempfile.TemporaryDirectory(dir=staging) as directory:
            candidate = pathlib.Path(directory) / "replica"
            primary.fetch_file(key, candidate)
            if base.hash_file(candidate) != (sha256, size):
                raise base.IntegrityError("primary data failed mirror checksum")
            mirror.put_file(candidate, sha256, size)
    if not mirror.verify(key, sha256, size, full_hash=True):
        raise base.IntegrityError("mirror data failed post-copy checksum")
    receipt = {"key": key, "sha256": sha256, "size": size}
    payload = (json.dumps(receipt, sort_keys=True) + "\n").encode("utf-8")
    local.write_atomic(
        root / "state" / "replicated" / f"{sha256}.json", payload
    )
    return True
