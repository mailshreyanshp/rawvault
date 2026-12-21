"""Filesystem storage with checked, durable, write-once publication."""

import hashlib
import os
import pathlib
import shutil
import stat
import tempfile

import filelock

import rawvault.storage.base as base


def sync_directory(path: pathlib.Path) -> None:
    """Durably record a POSIX directory entry when supported."""
    if os.name == "nt":
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_atomic(path: pathlib.Path, payload: bytes) -> None:
    """Atomically replace a derived artifact after flushing its bytes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    temporary = pathlib.Path(handle.name)
    try:
        with handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def publish_file(
    source: pathlib.Path,
    destination: pathlib.Path,
    sha256: str,
    size: int,
    lock_path: pathlib.Path,
) -> None:
    """Check source bytes before promoting them under a process lock.

    Existing objects are verified in full. A conflicting file is an integrity
    error. A failed publication leaves the source available for retry.
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with filelock.FileLock(lock_path, timeout=30):
        if destination.exists():
            if base.hash_file(destination) != (sha256, size):
                raise base.IntegrityError("immutable object conflicts")
            return
        destination.parent.mkdir(parents=True, exist_ok=True)
        handle = tempfile.NamedTemporaryFile(
            dir=destination.parent, prefix=".staging-", delete=False
        )
        temporary = pathlib.Path(handle.name)
        try:
            digest = hashlib.sha256()
            count = 0
            with source.open("rb") as stream, handle:
                while chunk := stream.read(base.CHUNK_SIZE):
                    handle.write(chunk)
                    digest.update(chunk)
                    count += len(chunk)
                if (digest.hexdigest(), count) != (sha256, size):
                    raise base.IntegrityError("staged object changed")
                os.chmod(temporary, 0o444)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, destination)
            sync_directory(destination.parent)
        finally:
            handle.close()
            if temporary.exists():
                os.chmod(temporary, stat.S_IWRITE | stat.S_IREAD)
                temporary.unlink()


class LocalCASBackend:
    """Filesystem CAS rooted at a private vault directory."""

    def __init__(self, root: pathlib.Path) -> None:
        """Set the directory that owns archive objects and write locks."""
        self.root = root

    def put_file(self, path: pathlib.Path, sha256: str, size: int) -> str:
        """Place a validated blob in its content-addressed location."""
        key = base.blob_key(sha256)
        lock = self.root / "staging" / "locks" / f"{sha256}.lock"
        publish_file(path, self.root / key, sha256, size, lock)
        return key

    def verify(
        self, key: str, sha256: str, size: int, *, full_hash: bool = False
    ) -> bool:
        """Check a recorded object size and optionally its complete digest."""
        path = self.root / base.key_path(key)
        if not path.is_file() or path.stat().st_size != size:
            return False
        return not full_hash or base.hash_file(path) == (sha256, size)

    def fetch_file(self, key: str, destination: pathlib.Path) -> None:
        """Copy object bytes to caller-owned temporary storage."""
        with (self.root / base.key_path(key)).open("rb") as source:
            with destination.open("wb") as target:
                shutil.copyfileobj(source, target, base.CHUNK_SIZE)
