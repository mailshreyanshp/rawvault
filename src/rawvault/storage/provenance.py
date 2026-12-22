"""Read and publish bounded, immutable archive provenance."""

import hashlib
import json
import os
import pathlib
import tempfile

import rawvault.config
import rawvault.ledger
import rawvault.runner
import rawvault.storage.base as base
import rawvault.storage.local as local
import rawvault.storage.s3_compat as s3_compat

PREFIXES = ("provenance/licenses/", "provenance/timestamps/")
RECORD_LIMIT = 64_000_000


def canonical_bytes(value: object) -> bytes:
    """Serialize manifest metadata with a stable UTF-8 representation."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()


def _record_key(key: str) -> None:
    base.key_path(key)
    if not key.startswith(PREFIXES):
        raise ValueError("Object key is outside immutable provenance")


class Store:
    """Publish provenance metadata and shared CAS blobs without replacement."""

    def __init__(
        self, root: pathlib.Path, cloud: s3_compat.S3CompatBackend | None = None
    ) -> None:
        """Select local or S3-compatible storage."""
        self.root = root.resolve()
        self.cloud = cloud

    def _path(self, key: str) -> pathlib.Path:
        path = self.root / base.key_path(key)
        if path.resolve() != path:
            raise base.IntegrityError("Archive path traverses a symlink")
        return path

    def keys(self, prefix: str) -> tuple[str, ...]:
        """List one provenance subtree or the verified ledger namespace."""
        if prefix != "ledger/":
            _record_key(prefix + "_")
        if not prefix.endswith("/"):
            raise ValueError("Expected an archive directory prefix")
        if self.cloud is not None:
            if prefix == "ledger/":
                return self.cloud.ledger_keys()
            return self.cloud.keys(prefix)
        keys = tuple(
            path.relative_to(self.root).as_posix()
            for path in sorted(self._path(prefix.rstrip("/")).rglob("*"))
            if path.is_file() and not path.name.startswith(".staging-")
        )
        if prefix == "ledger/":
            for key in keys:
                rawvault.ledger.validate_key(key)
        return keys

    def read(self, key: str, limit: int = RECORD_LIMIT) -> bytes:
        """Read a bounded provenance or ledger object."""
        if key.startswith("ledger/"):
            rawvault.ledger.validate_key(key)
        else:
            _record_key(key)
        if self.cloud is not None:
            return self.cloud.read_object(key, limit)
        with self._path(key).open("rb") as source:
            payload = source.read(limit + 1)
        if len(payload) > limit:
            raise base.IntegrityError("Stored object exceeds read limit")
        return payload

    def put_provenance_record(self, key: str, payload: bytes) -> str:
        """Publish once, accepting only byte-identical retries."""
        _record_key(key)
        if len(payload) > RECORD_LIMIT:
            raise ValueError("Provenance record exceeds write limit")
        return self._put(key, payload)

    def put_blob_once(self, payload: bytes) -> str:
        """Publish exact snapshot bytes in the shared SHA-256 namespace."""
        return self._put(
            base.blob_key(hashlib.sha256(payload).hexdigest()), payload
        )

    def _put(self, key: str, payload: bytes) -> str:
        digest = hashlib.sha256(payload).hexdigest()
        if self.cloud is not None and self.cloud.verify(
            key, digest, len(payload)
        ):
            return key
        with tempfile.TemporaryDirectory() as scratch:
            source = pathlib.Path(scratch) / "object"
            source.write_bytes(payload)
            if self.cloud is None:
                lock_id = hashlib.sha256(key.encode()).hexdigest()
                lock_name = (
                    digest
                    if key.startswith("blobs/")
                    else f"provenance-{lock_id}"
                )
                local.publish_file(
                    source,
                    self._path(key),
                    digest,
                    len(payload),
                    self._path(f"staging/locks/{lock_name}.lock"),
                )
            else:
                self.cloud.put_object(key, source, digest, len(payload))
                if not self.cloud.verify(key, digest, len(payload)):
                    raise base.IntegrityError("Provenance read-back failed")
        return key


def open_store(
    root: pathlib.Path,
    settings: rawvault.config.Settings,
    *,
    require_cloud: bool,
) -> Store:
    """Fail closed for hosted workflows and explicit cloud operations."""
    if os.environ.get("GITHUB_ACTIONS") == "true" or require_cloud:
        if (
            not all(
                os.environ.get(name)
                for name in (
                    "VAULT_CLOUD_ENDPOINT",
                    "VAULT_CLOUD_ACCESS_KEY_ID",
                    "VAULT_CLOUD_SECRET_ACCESS_KEY",
                    "VAULT_CLOUD_BUCKET",
                )
            )
            or os.environ.get("VAULT_STORAGE_MODE") != "s3_compat"
        ):
            raise ValueError(
                "Provenance requires configured private cloud storage"
            )
    return Store(root, rawvault.runner.cloud_backend(settings))
