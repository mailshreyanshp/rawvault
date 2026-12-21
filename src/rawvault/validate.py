"""Validate streamed content before it can enter immutable storage."""

import csv
import dataclasses
import gzip
import hashlib
import json
import os
import pathlib
import re
import struct
import uuid
import zipfile
import zlib
from typing import BinaryIO

import httpx

import rawvault.net

_SNIFF_BYTES = 65_536
_ZIP_TRAILER_BYTES = 65_557
_ZIP_DIRECTORY_BYTES_PER_ENTRY = 8192
_XML_START = re.compile(r"<(?:\?xml\s|[A-Za-z_][\w:.\-]*[\s/>])")
_PLAIN_DENIALS = frozenset(
    {
        "404",
        "404 not found",
        "access denied",
        "forbidden",
        "not found",
        "unauthorized",
    }
)


class ValidationError(ValueError):
    """Indicate that a response cannot be promoted."""


@dataclasses.dataclass(frozen=True, slots=True)
class StagedBlob:
    """Report the verified bytes and digest of a staged candidate."""

    path: pathlib.Path
    sha256: str
    size: int


def _expected_length(response: httpx.Response) -> int | None:
    raw_length = response.headers.get("Content-Length")
    if raw_length is None:
        return None
    if not re.fullmatch(r"[0-9]{1,20}", raw_length):
        raise ValidationError("Invalid Content-Length header")
    return int(raw_length)


def _zip_directory(path: pathlib.Path) -> tuple[int, int]:
    """Read ZIP directory limits before allocating metadata for its members."""
    with path.open("rb") as source:
        source.seek(0, os.SEEK_END)
        end = source.tell()
        source.seek(max(0, end - _ZIP_TRAILER_BYTES))
        trailer = source.read()
        cursor = len(trailer)
        while (cursor := trailer.rfind(b"PK\x05\x06", 0, cursor)) != -1:
            record = trailer[cursor : cursor + 22]
            if len(record) != 22:
                continue
            _, disk, start_disk, disk_count, count, size, offset, comment = (
                struct.unpack("<4s4H2IH", record)
            )
            if len(trailer) - cursor != 22 + comment:
                continue
            if disk or start_disk or disk_count != count:
                raise ValidationError("Split ZIP archives are unsupported")
            absolute_end = end - len(trailer) + cursor
            if count == 0xFFFF or size == 0xFFFFFFFF or offset == 0xFFFFFFFF:
                return _zip64_directory(source, absolute_end)
            if size + offset > absolute_end:
                raise ValidationError("Invalid ZIP central directory bounds")
            return count, size
    raise ValidationError("ZIP end-of-directory record is missing")


def _zip64_directory(source: BinaryIO, absolute_end: int) -> tuple[int, int]:
    if absolute_end < 20:
        raise ValidationError("ZIP64 directory locator is missing")
    source.seek(absolute_end - 20)
    sig, disk, position, disks = struct.unpack("<4sIQI", source.read(20))
    if sig != b"PK\x06\x07" or disk or disks != 1:
        raise ValidationError("Invalid ZIP64 directory locator")
    if position + 56 > absolute_end - 20:
        raise ValidationError("Invalid ZIP64 end record bounds")
    source.seek(position)
    record = struct.unpack("<4sQ2H2I4Q", source.read(56))
    sig, size, _, _, disk, start_disk, disk_count, count, length, offset = (
        record
    )
    if (
        sig != b"PK\x06\x06"
        or size < 44
        or position + 12 + size != absolute_end - 20
        or disk
        or start_disk
        or disk_count != count
        or offset + length > position
    ):
        raise ValidationError("Invalid ZIP64 central directory bounds")
    return count, length


def _check_zip(
    path: pathlib.Path,
    member_cap: int,
    expansion_ratio: float,
    max_expanded_bytes: int,
) -> None:
    count, directory_bytes = _zip_directory(path)
    if count > member_cap:
        raise ValidationError("ZIP member count exceeds its limit")
    if directory_bytes > member_cap * _ZIP_DIRECTORY_BYTES_PER_ENTRY:
        raise ValidationError("ZIP central directory exceeds its byte limit")
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) != count:
                raise ValidationError("ZIP member count does not match header")
            if len({entry.filename for entry in entries}) != count:
                raise ValidationError("ZIP contains duplicate member names")
            expanded = 0
            compressed = 0
            for entry in entries:
                expanded += entry.file_size
                compressed += entry.compress_size
                if (
                    expanded > max_expanded_bytes
                    or entry.file_size
                    > expansion_ratio * max(entry.compress_size, 1)
                ):
                    raise ValidationError("ZIP expansion exceeds its limit")
            if expanded > expansion_ratio * max(compressed, 1):
                raise ValidationError("ZIP expansion exceeds its limit")
            if archive.testzip() is not None:
                raise ValidationError("ZIP CRC failed")
    except (
        EOFError,
        NotImplementedError,
        RuntimeError,
        zipfile.BadZipFile,
        zlib.error,
    ):
        raise ValidationError("ZIP content is invalid or unsupported") from None


def _check_gzip(
    path: pathlib.Path,
    chunk_size: int,
    ratio: float,
    max_expanded_bytes: int,
) -> None:
    cap = min(max_expanded_bytes, path.stat().st_size * ratio)
    total = 0
    prefix = bytearray()
    try:
        with gzip.open(path, "rb") as stream:
            while chunk := stream.read(chunk_size):
                total += len(chunk)
                if total > cap:
                    raise ValidationError("GZIP expansion exceeds its limit")
                if len(prefix) < _SNIFF_BYTES:
                    prefix.extend(chunk[: _SNIFF_BYTES - len(prefix)])
    except (EOFError, gzip.BadGzipFile, zlib.error):
        raise ValidationError("GZIP content is corrupt") from None
    if rawvault.net.looks_like_html(bytes(prefix)):
        raise ValidationError("GZIP contains an HTML document")


def _check_json(prefix: str, complete: bool, line_delimited: bool) -> None:
    if line_delimited:
        line, sep, _ = prefix.partition("\n")
        document = line if sep or complete else ""
    else:
        document = prefix if complete else ""
    if not prefix.startswith(("{", "[")):
        raise ValidationError("JSON data must start with an object or array")
    if document:
        try:
            json.loads(document)
        except (ValueError, RecursionError):
            raise ValidationError("Invalid JSON prefix") from None


def _check_csv(prefix: str, complete: bool) -> None:
    header, sep, _ = prefix.partition("\n")
    if not sep and not complete:
        raise ValidationError("CSV header exceeds its byte limit")
    if header.startswith(("{", "[", "<")):
        raise ValidationError("CSV prefix resembles a different format")
    try:
        cells = next(csv.reader([header.rstrip("\r")], strict=True))
    except (csv.Error, StopIteration):
        raise ValidationError("Invalid CSV header") from None
    if not cells or any(not cell.strip() for cell in cells):
        raise ValidationError("CSV header has an empty column")


def _check_prefix(
    content: bytes, content_format: str, complete: bool, content_type: str
) -> None:
    if content_format in {"bin", "binary"}:
        return
    if not content:
        raise ValidationError("Response has no content")
    if content_format == "zip" and content.startswith(
        (b"PK\x03\x04", b"PK\x05\x06")
    ):
        return
    if content_format in {"gz", "gzip"} and content.startswith(b"\x1f\x8b"):
        return
    if content_format != "html" and (
        rawvault.net.looks_like_html(content) or "text/html" in content_type
    ):
        raise ValidationError("Expected data but received HTML")
    reason = rawvault.net.html_block_reason(content)
    if reason:
        raise ValidationError(reason)
    if content_format == "zip":
        raise ValidationError("ZIP magic bytes are missing")
    if content_format in {"gz", "gzip"}:
        raise ValidationError("GZIP magic bytes are missing")
    encoding = (
        "utf-16"
        if content.startswith((b"\xff\xfe", b"\xfe\xff"))
        else "utf-8-sig"
    )
    if content_format not in {"csv", "json", "jsonl", "xml", "html"}:
        raise ValidationError("Unknown validation format")
    try:
        prefix = content.decode(encoding, errors="strict").lstrip()
    except UnicodeDecodeError as exc:
        if complete or exc.end != len(content):
            raise ValidationError("Invalid text encoding") from None
        prefix = content[: exc.start].decode(encoding).lstrip()
    if "\0" in prefix or prefix.strip().casefold() in _PLAIN_DENIALS:
        raise ValidationError("Text prefix contains a denial or invalid bytes")
    if content_format in {"json", "jsonl"}:
        _check_json(prefix, complete, content_format == "jsonl")
    elif content_format == "xml":
        if not _XML_START.match(prefix) or "<!doctype" in prefix.casefold():
            raise ValidationError("Invalid or unsafe XML prefix")
    elif content_format == "csv":
        _check_csv(prefix, complete)
    elif not rawvault.net.looks_like_html(content):
        raise ValidationError("Missing HTML document marker")


def stage_response(
    response: httpx.Response,
    destination: pathlib.Path,
    *,
    format: str,
    min_bytes: int,
    max_bytes: int,
    chunk_size: int,
    expansion_ratio: float = 200.0,
    zip_members: int = 10_000,
    max_expanded_bytes: int = 4 * 1024**3,
) -> StagedBlob | None:
    """Stage and validate a response, returning no candidate for HTTP 304."""
    if response.status_code == 304:
        return None
    if response.status_code != 200:
        raise ValidationError(f"Invalid HTTP status {response.status_code}")
    expected = _expected_length(response)
    if expected is not None and not min_bytes <= expected <= max_bytes:
        raise ValidationError("Advertised size outside configured byte bounds")
    destination.parent.mkdir(parents=True, exist_ok=True)
    total = 0
    prefix = bytearray()
    digest = hashlib.sha256()
    complete = False
    file = destination.open("xb")
    try:
        with file:
            for chunk in rawvault.net.iter_identity_bytes(response, chunk_size):
                total += len(chunk)
                if total > max_bytes:
                    raise ValidationError(
                        "Body exceeds configured byte ceiling"
                    )
                if len(prefix) < _SNIFF_BYTES:
                    prefix.extend(chunk[: _SNIFF_BYTES - len(prefix)])
                digest.update(chunk)
                file.write(chunk)
            if total < min_bytes:
                raise ValidationError("Body is below configured byte floor")
            if expected is not None and total != expected:
                raise ValidationError("Content-Length does not match body size")
            _check_prefix(
                bytes(prefix),
                format.lower().lstrip("."),
                total == len(prefix),
                response.headers.get("Content-Type", "").lower(),
            )
            file.flush()
            os.fsync(file.fileno())
        if format.lower().lstrip(".") == "zip":
            _check_zip(
                destination, zip_members, expansion_ratio, max_expanded_bytes
            )
        if format.lower().lstrip(".") in {"gz", "gzip"}:
            _check_gzip(
                destination, chunk_size, expansion_ratio, max_expanded_bytes
            )
        complete = True
        return StagedBlob(destination, digest.hexdigest(), total)
    finally:
        if not complete:
            destination.unlink(missing_ok=True)


def quarantine_anomaly(
    path: pathlib.Path,
    directory: pathlib.Path,
    *,
    expected_bytes: int | float,
    actual_bytes: int,
    ratio: float,
    force_accept: bool = False,
) -> bool:
    """Quarantine a suspicious byte drop and atomically publish its report."""
    if force_accept or actual_bytes >= expected_bytes * ratio:
        return False
    directory.mkdir(parents=True, exist_ok=True)
    stem = uuid.uuid4().hex
    quarantined = directory / f"{stem}.part"
    temporary = directory / f"{stem}.json.tmp"
    report = directory / f"{stem}.json"
    with temporary.open("x", encoding="utf-8") as forensic:
        json.dump(
            {
                "reason": "byte_drop",
                "expected_bytes": expected_bytes,
                "actual_bytes": actual_bytes,
                "minimum_ratio": ratio,
                "quarantine_file": quarantined.name,
            },
            forensic,
            sort_keys=True,
        )
        forensic.write("\n")
        forensic.flush()
        os.fsync(forensic.fileno())
    os.replace(path, quarantined)
    os.replace(temporary, report)
    return True
