"""Test standard OpenTimestamps proofs and immutable archive lifecycle."""

import hashlib
import pathlib
import stat
import tempfile
import unittest
import unittest.mock

import httpx
import opentimestamps.core.notary as notary  # type: ignore[import-untyped]
import opentimestamps.core.op as op  # type: ignore[import-untyped]
import opentimestamps.core.serialize as codec  # type: ignore[import-untyped]
import opentimestamps.core.timestamp as ots  # type: ignore[import-untyped]
import typer.testing

import rawvault.cli
import rawvault.config
import rawvault.net
import rawvault.ots_protocol as protocol
import rawvault.provenance_http as http
import rawvault.storage.base as base
import rawvault.storage.provenance as provenance
import rawvault.timestamps as timestamps

_GOOD = "https://good.example"
_BAD = "https://bad.example"
_VERIFIER = "https://bitcoin.example/api"
_SENTINEL = b"Private memo sentinel that must never be stored."


def _response(digest: bytes, *, upgraded: bool) -> bytes:
    tree = ots.Timestamp(digest)
    if upgraded:
        # Match the branch operation used by the issuance fixture.
        tree.ops.add(op.OpSHA256()).attestations.add(
            notary.BitcoinBlockHeaderAttestation(321)
        )
    else:
        tree.attestations.add(notary.PendingAttestation(_GOOD))
    stream = codec.BytesSerializationContext()
    tree.serialize(stream)
    return bytes(stream.getbytes())


class TimestampsTest(unittest.TestCase):
    """Exercise pending, upgraded, verified, and failure states offline."""

    def setUp(self) -> None:
        """Make an isolated store and two test calendars."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = pathlib.Path(scratch.name)
        (self.root / "config").mkdir()
        (self.root / "config/settings.yaml").write_text("{}", encoding="utf-8")
        self.store = provenance.Store(self.root / "data")
        self.settings = rawvault.config.Settings(max_attempts=1)
        self.calendars = protocol.Calendars(self.settings, (_BAD, _GOOD))
        self.fail_all = False
        self.root_digest = b""
        self.client = http.client

    def _exchange(self, url: str, *, digest: bytes | None = None) -> bytes:
        if self.fail_all or url.startswith(_BAD):
            raise rawvault.net.NetworkError("Upstream HTTP 403", status=403)
        if digest is not None:
            self.root_digest = digest
            return _response(digest, upgraded=False)
        return _response(bytes.fromhex(url.rsplit("/", 1)[1]), upgraded=True)

    def _stamp(
        self, identifier: str
    ) -> tuple[timestamps.Manifest, timestamps.Status]:
        entry = timestamps.track_entry(
            None,
            hashlib.sha256(identifier.encode()).hexdigest(),
            identifier,
            "synthetic",
        )
        with (
            unittest.mock.patch.object(
                self.calendars, "_exchange", side_effect=self._exchange
            ),
            unittest.mock.patch("rawvault.alerts.notify"),
        ):
            record, status = timestamps.stamp(
                self.store,
                self.calendars,
                "track_record",
                entries=(entry,),
                record_id=identifier,
            )
        if record is None or status is None:
            self.fail("Expected a manifest and status")
        return record, status

    def _verify_client(
        self,
        settings: rawvault.config.Settings,
        url: str,
        hosts: tuple[str, ...],
        *,
        mismatch: bool = False,
    ) -> rawvault.net.ScopedHttpClient:
        root = (
            b"x" * 32 if mismatch else hashlib.sha256(self.root_digest).digest()
        )
        header = bytes(36) + root + (123).to_bytes(4, "little") + bytes(8)
        block = hashlib.sha256(hashlib.sha256(header).digest()).digest()[::-1]

        def respond(request: httpx.Request) -> httpx.Response:
            body = (
                block.hex()
                if request.url.path.endswith("/321")
                else header.hex()
            )
            return httpx.Response(200, text=body)

        return self.client(
            settings,
            url,
            hosts,
            transport=httpx.MockTransport(respond),
            resolve=lambda _: ("93.184.216.34",),
        )

    def test_canonical_chain_and_missing_link_detection(self) -> None:
        """Replay genesis through three records and detect a removed link."""
        self.assertEqual(
            provenance.canonical_bytes({"z": "é", "a": 1}),
            provenance.canonical_bytes({"a": 1, "z": "é"}),
        )
        first, _ = self._stamp("first")
        second, _ = self._stamp("second")
        third, _ = self._stamp("third")
        self.assertIsNone(first.previous_manifest_sha256)
        self.assertEqual(second.previous_manifest_sha256, first.sha256)
        self.assertEqual(third.previous_manifest_sha256, second.sha256)
        self.assertEqual(
            len(timestamps.verify(self.store, self.settings, "all", None)), 3
        )
        path = self.store.root / second.key
        path.chmod(stat.S_IWRITE | stat.S_IREAD)
        path.unlink()
        with self.assertRaisesRegex(base.IntegrityError, "missing link"):
            timestamps.verify(self.store, self.settings, "all", None)

    def test_partial_calendars_and_retry_same_manifest(self) -> None:
        """Retain a failed manifest and restamp it without changing the hash."""
        self.fail_all = True
        missing, failed = self._stamp("retry")
        self.assertEqual(failed.status, "stamp_failed")
        self.assertEqual(self.store.read(missing.key), missing.payload)
        self.fail_all = False
        retry, pending = self._stamp("retry")
        self.assertEqual(retry, missing)
        self.assertEqual(pending.status, "pending")
        self.assertEqual(pending.revision, 2)
        self.assertEqual(pending.calendars_succeeded, (_GOOD,))
        proof = self.store.read(pending.ots_keys[0])
        protocol.parse_receipt(proof, bytes.fromhex(retry.sha256))

    def test_pending_upgrade_preserves_proofs_and_verifies_merkle_root(
        self,
    ) -> None:
        """Append a new detached proof and check the Bitcoin header bytes."""
        record, pending = self._stamp("upgrade")
        original = self.store.read(pending.ots_keys[0])
        with (
            unittest.mock.patch.object(
                self.calendars, "_exchange", side_effect=self._exchange
            ),
            unittest.mock.patch.object(
                http, "client", side_effect=self._verify_client
            ),
        ):
            results = timestamps.upgrade(
                self.store, self.calendars, "all", _VERIFIER, dry_run=False
            )
        self.assertEqual(
            [status.status for status in results],
            ["calendar_upgraded", "bitcoin_verified"],
        )
        self.assertEqual(results[-1].bitcoin_block_height, 321)
        self.assertEqual(self.store.read(pending.ots_keys[0]), original)
        self.assertIn(".confirmed.", results[-1].ots_keys[0])
        self.assertEqual(
            results[0].parent_ots_key,
            pending.ots_keys[0],
        )
        self.assertEqual(self._stamp("upgrade"), (record, results[-1]))
        for key in (
            record.key,
            pending.ots_keys[0],
            results[-1].ots_keys[0],
            record.stem + ".status.00000001.json",
        ):
            with self.subTest(key=key), self.assertRaises(base.IntegrityError):
                self.store.put_provenance_record(key, b"overwrite")
        with self.assertRaises(ValueError):
            self.store.put_provenance_record("derived/proof.ots", b"disallowed")

    def test_mismatched_merkle_root_records_failure_and_pages(self) -> None:
        """Reject a mismatched header root and select urgent alert delivery."""
        self._stamp("mismatch")
        with (
            unittest.mock.patch.object(
                self.calendars, "_exchange", side_effect=self._exchange
            ),
            unittest.mock.patch.object(
                http,
                "client",
                side_effect=lambda *args: self._verify_client(
                    *args, mismatch=True
                ),
            ),
            unittest.mock.patch.object(
                timestamps, "configured_calendars", return_value=self.calendars
            ),
            unittest.mock.patch.dict(
                "os.environ", {"OTS_VERIFY_ESPLORA_URL": _VERIFIER}, clear=True
            ),
            unittest.mock.patch("rawvault.alerts.notify") as alert,
        ):
            result = typer.testing.CliRunner().invoke(
                rawvault.cli.app,
                [
                    "--root",
                    str(self.root),
                    "upgrade-timestamps",
                    "--verify-bitcoin",
                ],
            )
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("verification_failed", result.output)
        alert.assert_called_once()
        self.assertTrue(alert.call_args.kwargs["urgent"])

    def test_track_record_file_is_digest_only(self) -> None:
        """Hash a local file without storing its name or content."""
        path = self.root / "private-input.txt"
        path.write_bytes(_SENTINEL)
        with (
            unittest.mock.patch.object(
                self.calendars, "_exchange", side_effect=self._exchange
            ),
            unittest.mock.patch.object(
                timestamps, "configured_calendars", return_value=self.calendars
            ),
            unittest.mock.patch.dict("os.environ", {}, clear=True),
        ):
            result = typer.testing.CliRunner().invoke(
                rawvault.cli.app,
                [
                    "--root",
                    str(self.root),
                    "stamp-timestamps",
                    "--scope",
                    "track_record",
                    "--file",
                    str(path),
                    "--record-id",
                    "note-1",
                ],
            )
        self.assertEqual(result.exit_code, 0, result.output)
        record = timestamps.chain(self.store, "track_record")[0]
        self.assertEqual(
            record.entries[0].sha256, hashlib.sha256(_SENTINEL).hexdigest()
        )
        self.assertEqual(record.entries[0].byte_size, len(_SENTINEL))
        stored = b"".join(
            self.store.read(key)
            for key in self.store.keys("provenance/timestamps/")
        )
        self.assertNotIn(_SENTINEL, stored + result.output.encode())
        self.assertNotIn(path.name.encode(), stored + result.output.encode())
        self.assertFalse((self.store.root / "blobs").exists())

    def test_bad_calendar_origin_redirect_and_byte_cap(self) -> None:
        """Reject insecure origins and prevent redirected POST submissions."""
        for url in (
            "http://bad.example",
            "https://127.0.0.1",
            "https://169.254.169.254",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                protocol.calendar_urls(url)

        def client(
            settings: rawvault.config.Settings,
            url: str,
            hosts: tuple[str, ...],
        ) -> rawvault.net.ScopedHttpClient:
            return self.client(
                settings,
                url,
                hosts,
                transport=httpx.MockTransport(handler),
                resolve=lambda _: ("93.184.216.34",),
            )

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                self.assertEqual(request.content, bytes(32))
                return httpx.Response(
                    302,
                    headers={"Location": "https://elsewhere.example/digest"},
                )
            return httpx.Response(
                200, content=b"x" * (protocol.RESPONSE_LIMIT + 1)
            )

        with unittest.mock.patch.object(http, "client", side_effect=client):
            with self.assertRaisesRegex(rawvault.net.NetworkError, "redirect"):
                self.calendars.submit(_GOOD, bytes(32))
            with self.assertRaisesRegex(
                rawvault.net.NetworkError, "byte limit"
            ):
                self.calendars._exchange(_GOOD)

    def test_hosted_cloud_requirement_and_copy_filters(self) -> None:
        """Fail closed on Actions and include both copy namespaces."""
        with unittest.mock.patch.dict(
            "os.environ", {"GITHUB_ACTIONS": "true"}, clear=True
        ):
            for command in (
                ["stamp-timestamps", "--scope", "ledger"],
                ["upgrade-timestamps"],
            ):
                result = typer.testing.CliRunner().invoke(
                    rawvault.cli.app, ["--root", str(self.root), *command]
                )
                self.assertNotEqual(result.exit_code, 0)
                self.assertIn("private cloud", str(result.exception))
        for extension in ("ps1", "sh"):
            script = pathlib.Path(
                f"scripts/mirror_to_pc.{extension}"
            ).read_text()
            self.assertIn("/provenance/licenses/**", script)
            self.assertIn("/provenance/timestamps/**", script)
            self.assertNotIn("--delete", script)
            self.assertNotIn("rclone " + "sync", script)


if __name__ == "__main__":
    unittest.main()
