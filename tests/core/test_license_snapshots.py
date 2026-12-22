"""Verify scoped and immutable license snapshots with synthetic responses."""

import datetime
import hashlib
import pathlib
import tempfile
import unittest
import unittest.mock

import httpx
import pydantic

import rawvault.alerts
import rawvault.config
import rawvault.license_snapshots as snapshots
import rawvault.net
import rawvault.provenance_http as http
import rawvault.storage.base as base
import rawvault.storage.provenance as provenance

_URL = "https://terms.example/license"
_TIME = datetime.datetime(2027, 1, 3, 5, 23, tzinfo=datetime.UTC)


def _feed(
    url: str = _URL, name: str = "sample_feed"
) -> rawvault.config.FeedConfig:
    return rawvault.config.FeedConfig(
        feed_id=name,
        pattern="direct_file",
        discovery_url="https://source.example/data",
        allowed_hosts=("source.example",),
        license="Synthetic test terms",
        license_urls=(url,),
        license_allowed_hosts=("terms.example",),
    )


class LicenseSnapshotsTest(unittest.TestCase):
    """Exercise durable records, exact bytes, and change classifications."""

    def setUp(self) -> None:
        """Create an isolated vault and a bounded test transport."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.store = provenance.Store(pathlib.Path(scratch.name))
        self.settings = rawvault.config.Settings(max_attempts=1)
        self.body = b"<html><p>Terms A</p></html>"
        self.response_status = 200
        self.redirect = False
        self.capture_time = _TIME
        self.make_client = http.client

    def _respond(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if self.redirect:
            return httpx.Response(
                302, headers={"Location": "https://other.example/terms"}
            )
        return httpx.Response(
            self.response_status,
            content=self.body,
            headers={"Content-Type": "text/html", "ETag": '"synthetic"'},
        )

    def _client(
        self,
        settings: rawvault.config.Settings,
        url: str,
        hosts: tuple[str, ...],
    ) -> rawvault.net.ScopedHttpClient:
        return self.make_client(
            settings,
            url,
            hosts,
            transport=httpx.MockTransport(self._respond),
            resolve=lambda _: ("93.184.216.34",),
        )

    def _capture(
        self, feed: rawvault.config.FeedConfig
    ) -> tuple[str, snapshots.Snapshot]:
        with (
            unittest.mock.patch.object(
                http, "client", side_effect=self._client
            ),
            unittest.mock.patch.object(
                snapshots, "_capture_time", return_value=self.capture_time
            ),
        ):
            records, failed = snapshots.capture(
                self.store, (feed,), self.settings
            )
        self.capture_time += datetime.timedelta(seconds=1)
        self.assertFalse(failed)
        return records[0]

    def test_exact_blob_dedup_and_terms_changes(self) -> None:
        """Distinguish unchanged bytes, markup edits, and wording changes."""
        feed = _feed()
        with unittest.mock.patch.object(rawvault.alerts, "notify") as alert:
            key, initial = self._capture(feed)
            self.assertEqual(initial.change_status, "initial")
            self.assertEqual(
                initial.raw_sha256, hashlib.sha256(self.body).hexdigest()
            )
            self.assertEqual(snapshots.read_snapshot(self.store, key), initial)
            self.assertEqual(
                (self.store.root / str(initial.blob_key)).read_bytes(),
                self.body,
            )
            _, same = self._capture(feed)
            self.assertEqual(same.change_status, "unchanged")
            self.assertEqual(same.blob_key, initial.blob_key)
            self.assertEqual(
                len(
                    list(
                        (self.store.root / "blobs").rglob(
                            same.raw_sha256 or "_"
                        )
                    )
                ),
                1,
            )
            self.body = (
                b'<html nonce="fixture"><script>dynamic()</script>'
                b"<style>p{color:red}</style><p>Terms A</p><!-- hi --></html>"
            )
            _, markup = self._capture(feed)
            self.assertEqual(markup.change_status, "markup_only")
            alert.assert_not_called()
            self.body = b"<html><p>Terms B</p></html>"
            _, changed = self._capture(feed)
            self.assertEqual(changed.change_status, "content_changed")
            alert.assert_called_once()
            self.assertTrue(alert.call_args.kwargs["review"])
            self.assertFalse(alert.call_args.kwargs["urgent"])

    def test_configuration_and_redirect_boundaries(self) -> None:
        """Reject unsafe locators before fetching a redirected document."""
        for url in (
            "http://terms.example/license",
            "https://127.0.0.1/license",
            "https://169.254.169.254/",
            "https://[::1]/",
            "https://terms.example/license#fragment",
            "https://user@terms.example/license",
            "https://other.example/license",
        ):
            with (
                self.subTest(url=url),
                self.assertRaises(pydantic.ValidationError),
            ):
                _feed(url)
        self.redirect = True
        with unittest.mock.patch.object(
            http, "client", side_effect=self._client
        ):
            records, failed = snapshots.capture(
                self.store, (_feed(),), self.settings
            )
        self.assertTrue(failed)
        self.assertEqual(records[0][1].change_status, "fetch_failed")

    def test_forbidden_page_does_not_stop_other_feeds(self) -> None:
        """Record 403 for a publisher while archiving the next feed."""
        default_response = self._respond

        def respond(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/blocked":
                return httpx.Response(403)
            return default_response(request)

        with (
            unittest.mock.patch.object(self, "_respond", side_effect=respond),
            unittest.mock.patch.object(
                http, "client", side_effect=self._client
            ),
        ):
            records, failed = snapshots.capture(
                self.store,
                (
                    _feed("https://terms.example/blocked"),
                    _feed(name="next_feed"),
                ),
                self.settings,
            )
        self.assertFalse(failed)
        first, blocked = records[0]
        self.assertEqual(blocked.http_status, 403)
        self.assertEqual(snapshots.read_snapshot(self.store, first), blocked)
        self.assertEqual(records[1][1].change_status, "initial")

    def test_response_byte_cap(self) -> None:
        """Record oversized content without creating a blob."""
        self.body = b"x" * (snapshots.MAX_BYTES + 1)
        with unittest.mock.patch.object(
            http, "client", side_effect=self._client
        ):
            records, failed = snapshots.capture(
                self.store, (_feed(),), self.settings
            )
        self.assertTrue(failed)
        self.assertEqual(records[0][1].change_status, "fetch_failed")
        self.assertFalse((self.store.root / "blobs").exists())

    def test_write_once_namespaces_and_cloud_guard(self) -> None:
        """Reject conflicting bytes and fail closed with missing credentials."""
        key = "provenance/licenses/sample/abc/2027-01-03T052300Z.json"
        self.store.put_provenance_record(key, b"first")
        self.store.put_provenance_record(key, b"first")
        with self.assertRaises(base.IntegrityError):
            self.store.put_provenance_record(key, b"different")
        with self.assertRaises(ValueError):
            self.store.put_provenance_record("ledger/other.json", b"denied")
        with (
            unittest.mock.patch.dict(
                "os.environ", {"GITHUB_ACTIONS": "true"}, clear=True
            ),
            self.assertRaisesRegex(ValueError, "private cloud"),
        ):
            provenance.open_store(
                self.store.root, self.settings, require_cloud=False
            )


if __name__ == "__main__":
    unittest.main()
