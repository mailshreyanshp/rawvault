"""Checksum-verified conditional S3 object publication."""

import base64
import contextlib
import hashlib
import os
import pathlib
import tempfile
import urllib.parse
from typing import TYPE_CHECKING

import rawvault.ledger as ledger
import rawvault.storage.base as base
import rawvault.storage.local as local

if TYPE_CHECKING:
    import mypy_boto3_s3
    import mypy_boto3_s3.type_defs

_SINGLE_PUT_LIMIT = 5 * 1024**3
_MAX_OBJECT_SIZE = 5 * 1024**4
_PART_SIZE = 64 * 1024**2
_MAX_PARTS = 10_000
_PRECONDITION_FAILED = 412
_CONFLICT = 409


class CloudError(ValueError):
    """A cloud request failed with a safe, operator-facing diagnostic."""


class S3CompatBackend:
    """S3-compatible storage with atomic server-side write conditions."""

    def __init__(self, client: "mypy_boto3_s3.S3Client", bucket: str) -> None:
        """Connect immutable operations to an explicitly selected bucket."""
        self._client = client
        self._bucket = bucket

    def put_file(self, path: pathlib.Path, sha256: str, size: int) -> str:
        """Publish a content-addressed object and verify the stored bytes."""
        key = base.blob_key(sha256)
        self.put_object(key, path, sha256, size)
        return key

    def put_object(
        self, key: str, path: pathlib.Path, sha256: str, size: int
    ) -> None:
        """Publish a blob or ledger event only if the key is absent."""
        import botocore.exceptions

        base.key_path(key)
        if not 0 <= size <= _MAX_OBJECT_SIZE:
            raise CloudError("object size is outside S3 upload limits")
        if base.hash_file(path) != (sha256, size):
            raise base.IntegrityError("staged object changed")
        try:
            if size <= _SINGLE_PUT_LIMIT:
                self._put_single(key, path, sha256, size)
            elif not self.verify(key, sha256, size, full_hash=True):
                self._put_multipart(key, path, sha256, size)
            else:
                return
        except botocore.exceptions.ClientError as exc:
            status = exc.response.get("ResponseMetadata", {}).get(
                "HTTPStatusCode"
            )
            if status not in {_PRECONDITION_FAILED, _CONFLICT}:
                raise CloudError(
                    f"object publication returned HTTP {status}"
                ) from None
        except botocore.exceptions.BotoCoreError:
            raise CloudError("object publication transport failed") from None
        if not self.verify(key, sha256, size, full_hash=True):
            raise base.IntegrityError(
                "cloud object checksum verification failed"
            )

    def _put_single(
        self, key: str, path: pathlib.Path, sha256: str, size: int
    ) -> None:
        with path.open("rb") as stream:
            md5 = hashlib.file_digest(
                stream, lambda: hashlib.md5(usedforsecurity=False)
            )
            stream.seek(0)
            self._client.put_object(
                Bucket=self._bucket,
                Key=key,
                Body=stream,
                ContentLength=size,
                ContentMD5=base64.b64encode(md5.digest()).decode("ascii"),
                Metadata={"sha256": sha256},
                IfNoneMatch="*",
            )

    def _put_multipart(
        self, key: str, path: pathlib.Path, sha256: str, size: int
    ) -> None:
        metadata = {"sha256": sha256}
        begun = self._client.create_multipart_upload(
            Bucket=self._bucket, Key=key, Metadata=metadata
        )
        upload_id = begun["UploadId"]
        parts: list[mypy_boto3_s3.type_defs.CompletedPartTypeDef] = []
        part_size = max(_PART_SIZE, (size + _MAX_PARTS - 1) // _MAX_PARTS)
        with path.open("rb") as stream:
            for number in range(1, _MAX_PARTS + 1):
                if not (data := stream.read(part_size)):
                    break
                md5 = hashlib.md5(data, usedforsecurity=False).digest()
                part = self._client.upload_part(
                    Bucket=self._bucket,
                    Key=key,
                    UploadId=upload_id,
                    PartNumber=number,
                    Body=data,
                    ContentMD5=base64.b64encode(md5).decode("ascii"),
                )
                parts.append({"PartNumber": number, "ETag": part["ETag"]})
        self._client.complete_multipart_upload(
            Bucket=self._bucket,
            Key=key,
            UploadId=upload_id,
            MultipartUpload={"Parts": parts},
            IfNoneMatch="*",
        )

    def verify(
        self, key: str, sha256: str, size: int, *, full_hash: bool = False
    ) -> bool:
        """Check stored size, service or metadata checksum, and full bytes."""
        import botocore.exceptions

        base.key_path(key)
        try:
            head = self._client.head_object(Bucket=self._bucket, Key=key)
            if head.get("ContentLength") != size:
                return False
            if full_hash:
                response = self._client.get_object(Bucket=self._bucket, Key=key)
                with contextlib.closing(response["Body"]) as stream:
                    return base.hash_stream(stream) == (sha256, size)
            service = head.get("ChecksumSHA256")
            if service and head.get("ChecksumType") == "FULL_OBJECT":
                expected = base64.b64encode(bytes.fromhex(sha256)).decode(
                    "ascii"
                )
                return service == expected
            return head.get("Metadata", {}).get("sha256") == sha256
        except botocore.exceptions.ClientError as exc:
            status = exc.response.get("ResponseMetadata", {}).get(
                "HTTPStatusCode"
            )
            if status == 404:
                return False
            raise CloudError(
                f"object verification returned HTTP {status}"
            ) from None
        except botocore.exceptions.BotoCoreError:
            raise CloudError("object verification transport failed") from None

    def fetch_file(self, key: str, destination: pathlib.Path) -> None:
        """Read an object into caller-owned scratch space."""
        import botocore.exceptions

        base.key_path(key)
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=key)
            with contextlib.closing(response["Body"]) as stream:
                with destination.open("wb") as target:
                    for chunk in stream.iter_chunks(base.CHUNK_SIZE):
                        target.write(chunk)
        except botocore.exceptions.ClientError as exc:
            status = exc.response.get("ResponseMetadata", {}).get(
                "HTTPStatusCode"
            )
            raise CloudError(
                f"object retrieval returned HTTP {status}"
            ) from None
        except botocore.exceptions.BotoCoreError:
            raise CloudError("object retrieval transport failed") from None

    def read_object(self, key: str, limit: int) -> bytes:
        """Read one bounded object without logging provider details."""
        import botocore.exceptions

        base.key_path(key)
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=key)
            with contextlib.closing(response["Body"]) as stream:
                if response["ContentLength"] > limit:
                    raise CloudError("Stored object exceeds read limit")
                payload = stream.read(limit + 1)
                if len(payload) != response["ContentLength"]:
                    raise CloudError("Stored object read length differs")
                return payload
        except botocore.exceptions.ClientError as exc:
            status = exc.response.get("ResponseMetadata", {}).get(
                "HTTPStatusCode"
            )
            raise CloudError(f"Object read returned HTTP {status}") from None
        except botocore.exceptions.BotoCoreError:
            raise CloudError("Object read transport failed") from None

    def keys(self, prefix: str) -> tuple[str, ...]:
        """List validated object keys under an exact directory prefix."""
        import botocore.exceptions

        base.key_path(prefix.rstrip("/"))
        if not prefix.endswith("/"):
            raise CloudError("Object listing requires a directory prefix")
        keys = []
        try:
            paginator = self._client.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=self._bucket, Prefix=prefix):
                for entry in page.get("Contents", ()):
                    key = entry["Key"]
                    base.key_path(key)
                    if not key.startswith(prefix):
                        raise CloudError("Object escaped listing prefix")
                    keys.append(key)
        except botocore.exceptions.ClientError as exc:
            status = exc.response.get("ResponseMetadata", {}).get(
                "HTTPStatusCode"
            )
            raise CloudError(f"Object listing returned HTTP {status}") from None
        except botocore.exceptions.BotoCoreError:
            raise CloudError("Object listing transport failed") from None
        return tuple(sorted(keys))

    def ledger_keys(self) -> tuple[str, ...]:
        """List result ledger keys across all remote pages."""
        keys = self.keys("ledger/")
        for key in keys:
            ledger.validate_key(key)
        return keys


def from_env(prefix: str = "VAULT_CLOUD_") -> S3CompatBackend:
    """Create a bucket-scoped client using explicit process credentials."""
    import boto3.session
    import botocore.config

    names = ("ACCESS_KEY_ID", "SECRET_ACCESS_KEY", "BUCKET")
    settings = {name: os.environ.get(prefix + name, "") for name in names}
    missing = [prefix + name for name, value in settings.items() if not value]
    if missing:
        raise CloudError("missing cloud configuration: " + ", ".join(missing))
    endpoint = os.environ.get(prefix + "ENDPOINT") or None
    if endpoint is not None:
        parsed = urllib.parse.urlsplit(endpoint)
        if (
            parsed.scheme != "https"
            or parsed.hostname is None
            or parsed.username is not None
            or parsed.query
            or parsed.fragment
            or parsed.path not in {"", "/"}
        ):
            raise CloudError("cloud endpoint must be an HTTPS service origin")
        supported = parsed.hostname.endswith(
            (".r2.cloudflarestorage.com", ".amazonaws.com", ".amazonaws.com.cn")
        )
        if (
            not supported
            and os.environ.get(prefix + "CONDITIONAL_PUT_VERIFIED") != "1"
        ):
            raise CloudError(
                "cloud endpoint conditional writes require verification"
            )
    session = boto3.session.Session()
    client = session.client(
        "s3",
        endpoint_url=endpoint,
        region_name=os.environ.get(prefix + "REGION", "us-east-1"),
        aws_access_key_id=settings["ACCESS_KEY_ID"],
        aws_secret_access_key=settings["SECRET_ACCESS_KEY"],
        aws_session_token=os.environ.get(prefix + "SESSION_TOKEN"),
        config=botocore.config.Config(
            signature_version="s3v4",
            retries={"max_attempts": 3, "mode": "standard"},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
            connect_timeout=10,
            read_timeout=60,
        ),
    )
    return S3CompatBackend(client, settings["BUCKET"])


def fetch_ledger(backend: S3CompatBackend, root: pathlib.Path) -> int:
    """Materialize the cloud ledger and reject unpublished local events."""
    saved = {
        path.relative_to(root).as_posix()
        for path in (root / "ledger").rglob("*.json")
    }
    keys = backend.ledger_keys()
    if saved.difference(keys):
        raise CloudError(
            "Local ledger has unpublished events. Run rawvault sync-cloud "
            "or select a separate cloud vault."
        )
    staging = root / "staging"
    staging.mkdir(parents=True, exist_ok=True)
    count = 0
    with tempfile.TemporaryDirectory(dir=staging) as directory:
        candidate = pathlib.Path(directory) / "event.json"
        for key in keys:
            backend.fetch_file(key, candidate)
            event = ledger.read(candidate, key)
            checksum, size = base.hash_file(candidate)
            lock = staging / "locks" / f"{event.feed_id}__{event.run_id}.lock"
            local.publish_file(candidate, root / key, checksum, size, lock)
            count += 1
    return count


def upload_ledger(
    backend: S3CompatBackend, root: pathlib.Path, event_path: pathlib.Path
) -> None:
    """Conditionally publish an event after its blob writes have verified."""
    key = event_path.relative_to(root).as_posix()
    ledger.read(event_path, key)
    checksum, size = base.hash_file(event_path)
    backend.put_object(key, event_path, checksum, size)


def build_rclone_copy_command(source: str, destination: str) -> list[str]:
    """Construct an immutable, copy-only rclone invocation."""
    return [
        "rclone",
        "copy",
        "--immutable",
        "--checksum",
        "--",
        source,
        destination,
    ]
