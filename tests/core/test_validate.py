"""Verify validation failures, memory use, and forensic quarantine."""

import gzip
import hashlib
import io
import json
import pathlib
import tempfile
import tracemalloc
import unittest
import zipfile
from collections.abc import Iterator

import httpx

import rawvault.validate


class _HundredMegabytes(httpx.SyncByteStream):
    """Generate 100 MiB with a single reusable chunk."""

    chunk = bytes(1024**2)

    def __iter__(self) -> Iterator[bytes]:
        """Yield a repeatable payload without allocating 100 MiB."""
        for _ in range(100):
            yield self.chunk


class ValidationTest(unittest.TestCase):
    """Check rejected bytes cannot reach the promotion boundary."""

    def setUp(self) -> None:
        """Isolate files in a disposable temporary directory."""
        data = pathlib.Path("data")
        data.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=data)
        self.addCleanup(temporary.cleanup)
        self.path = pathlib.Path(temporary.name) / "archive.part"

    def _stage(
        self,
        response: httpx.Response,
        format: str,
        max_bytes: int = 1024 * 1024,
        min_bytes: int = 1,
    ) -> rawvault.validate.StagedBlob | None:
        return rawvault.validate.stage_response(
            response,
            self.path,
            format=format,
            min_bytes=min_bytes,
            max_bytes=max_bytes,
            chunk_size=1024**2,
        )

    def test_http_304_does_not_create_file(self) -> None:
        """Return a sentinel for a previously archived representation."""
        self.assertIsNone(self._stage(httpx.Response(304), "csv"))
        self.assertFalse(self.path.exists())

    def test_soft_404_and_challenge(self) -> None:
        """Reject a success status carrying HTML in place of data."""
        for data in (
            b"<html><title>Page not found</title></html>",
            b"<html>Verify you are human</html>",
            b"404 Not Found",
        ):
            with (
                self.subTest(data=data),
                self.assertRaises(rawvault.validate.ValidationError),
            ):
                self._stage(httpx.Response(200, content=data), "csv")
            self.assertFalse(self.path.exists())

    def test_size_bounds_and_content_length_mismatch(self) -> None:
        """Reject a payload outside both byte bounds and advertised size."""
        payload = b"id\n1\n"
        cases = (
            (httpx.Response(200, content=payload), 1, 2),
            (httpx.Response(200, content=payload), 10, 20),
            (
                httpx.Response(
                    200, content=payload, headers={"Content-Length": "20"}
                ),
                1,
                100,
            ),
        )
        for response, floor, cap in cases:
            with (
                self.subTest(floor=floor, cap=cap, headers=response.headers),
                self.assertRaises(rawvault.validate.ValidationError),
            ):
                self._stage(response, "csv", max_bytes=cap, min_bytes=floor)
            self.assertFalse(self.path.exists())

    def test_zip_expansion_and_bad_crc(self) -> None:
        """Reject compression bombs and ZIP payloads with corrupted members."""
        bomb = io.BytesIO()
        with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("repeated.csv", b"x" * 250_000)
        with self.assertRaisesRegex(
            rawvault.validate.ValidationError, "expansion"
        ):
            self._stage(httpx.Response(200, content=bomb.getvalue()), "zip")
        ordinary = io.BytesIO()
        with zipfile.ZipFile(ordinary, "w") as archive:
            archive.writestr("data.csv", b"id,amount\n1,23\n")
        corrupted = ordinary.getvalue().replace(b"1,23", b"1,24")
        with self.assertRaisesRegex(rawvault.validate.ValidationError, "CRC"):
            self._stage(httpx.Response(200, content=corrupted), "zip")
        self.assertFalse(self.path.exists())

    def test_gzip_rejects_truncation(self) -> None:
        """Require the stream footer and checksum to validate."""
        corrupt = gzip.compress(b"id\n1\n")[:-1]
        with self.assertRaisesRegex(
            rawvault.validate.ValidationError, "corrupt"
        ):
            self._stage(httpx.Response(200, content=corrupt), "gz")

    def test_quarantine_and_override(self) -> None:
        """Record the threshold and isolate suspiciously short content."""
        self.path.write_bytes(b"id\n1\n")
        quarantine = self.path.parent / "quarantine"
        self.assertFalse(
            rawvault.validate.quarantine_anomaly(
                self.path,
                quarantine,
                expected_bytes=100,
                actual_bytes=5,
                ratio=0.5,
                force_accept=True,
            )
        )
        self.assertTrue(self.path.is_file())
        self.assertTrue(
            rawvault.validate.quarantine_anomaly(
                self.path,
                quarantine,
                expected_bytes=100,
                actual_bytes=5,
                ratio=0.5,
            )
        )
        self.assertFalse(self.path.exists())
        report = json.loads(next(quarantine.glob("*.json")).read_text("utf-8"))
        self.assertEqual(report["reason"], "byte_drop")
        self.assertEqual(report["actual_bytes"], 5)
        self.assertEqual(
            (quarantine / report["quarantine_file"]).read_bytes(), b"id\n1\n"
        )

    def test_stream_100_mib_with_bounded_memory(self) -> None:
        """Stream 100 MiB through SHA-256 and verify bounded traced memory."""
        length = 100 * 1024**2
        response = httpx.Response(
            200,
            stream=_HundredMegabytes(),
            headers={"Content-Length": str(length)},
        )
        tracemalloc.start()
        try:
            blob = self._stage(response, "bin", max_bytes=length)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        if blob is None:
            self.fail("200 response did not stage a payload")
        digest = hashlib.sha256()
        for chunk in _HundredMegabytes():
            digest.update(chunk)
        self.assertEqual(blob.sha256, digest.hexdigest())
        self.assertEqual(blob.size, length)
        self.assertLess(peak, 8 * 1024**2)
