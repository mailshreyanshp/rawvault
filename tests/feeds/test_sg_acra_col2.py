"""Exercise ACRA metadata, tickets, and CSV headers without live calls."""

import json
import pathlib
import string
import unittest
from collections.abc import Mapping

import httpx
import pytest

import rawvault.config
import rawvault.contracts
import rawvault.feeds.sg_acra_col2
import rawvault.net
import rawvault.registry
import rawvault.worker

_FIXTURES = pathlib.Path("tests/fixtures/sg_acra_col2")
_TICKET = (
    "https://s3.ap-southeast-1.amazonaws.com/"
    "table-downloads-ingest.data.gov.sg/synthetic.csv?X-Amz-Signature=synthetic"
)


class _Context:
    def __init__(self, *, complete: bool = True, ticket: str = _TICKET) -> None:
        self.config = rawvault.config.FeedConfig(
            feed_id="sg_acra_col2",
            pattern="multi_step_download",
            discovery_url="https://api-production.data.gov.sg/fixture",
            allowed_hosts=("api-production.data.gov.sg",),
            api_authorized="Synthetic public API",
            license="Synthetic license",
        )
        self.settings = rawvault.config.Settings()
        self.cadence = "monthly"
        self.requests: list[tuple[str, Mapping[str, str] | None]] = []
        sample = json.loads((_FIXTURES / "partition.json").read_text("utf-8"))
        self.partitions = [
            {
                **sample,
                "datasetId": f"d_{index:032x}",
                "name": f"ACRA Information on Corporate Entities ('{name}')",
            }
            for index, name in enumerate((*string.ascii_uppercase, "Others"))
        ]
        if not complete:
            self.partitions.pop()
        self._ticket = ticket

    def get_json(
        self, url: str, *, headers: Mapping[str, str] | None = None
    ) -> object:
        """Return synthetic metadata, ready ticket, or initial pending state."""
        self.requests.append((url, headers))
        if url == self.config.discovery_url:
            return {"code": 0, "data": {"datasetMetadata": self.partitions}}
        if url.endswith("/initiate-download"):
            return {"code": 0, "data": {"message": "Initiated"}}
        if url.endswith("/poll-download"):
            data = (
                {"status": "DOWNLOAD_PENDING"}
                if len(self.requests) == 3
                else {"status": "DOWNLOAD_SUCCESS", "url": self._ticket}
            )
            return {"code": 0, "data": data}
        raise AssertionError("Unexpected synthetic API call")

    def get_text(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        robots: bool = True,
    ) -> str:
        """Reject HTML requests from this JSON-discovered feed."""
        raise AssertionError("ACRA used an unplanned HTML endpoint")

    def join_url(self, base: str, url: str) -> str:
        """Reject unexpected link joining for fixed provider API paths."""
        raise AssertionError("ACRA joined an unexpected URL")

    def env(self, name: str) -> str | None:
        """Return a harmless fixture value for the declared header."""
        return "fixture-value" if name == "DATA_GOV_SG_API_KEY" else None

    def state(
        self, resource_id: str
    ) -> rawvault.contracts.FeedStateSnapshot | None:
        """Start without archived history."""
        return None


class AcraTest(unittest.TestCase):
    """Check partition inventory, ticket polling, and CSV identity."""

    def test_inventory(self) -> None:
        """Keep 27 independent stable IDs with timestamp-based freshness."""
        ctx = _Context()
        targets = rawvault.feeds.sg_acra_col2.ADAPTER.discover(ctx)
        self.assertEqual(len(targets), 27)
        self.assertEqual(targets[-1].resource_id, "partition/others")
        self.assertEqual(
            targets[0].upstream_version, "2026-12-01T01:00:00+08:00"
        )
        self.assertTrue(all(target.skip_unchanged for target in targets))
        self.assertTrue(
            rawvault.feeds.sg_acra_col2.ADAPTER.post_check(
                ctx, targets[0], _FIXTURES / "partition.csv"
            ).accepted
        )

    def test_complete_partition_inventory_required(self) -> None:
        """Fail loudly for incomplete metadata."""
        with self.assertRaisesRegex(
            ValueError, "lacks an expected CSV partition"
        ):
            rawvault.feeds.sg_acra_col2.ADAPTER.discover(
                _Context(complete=False)
            )

    def test_download_ticket_is_ephemeral(self) -> None:
        """Poll boundedly and pass provider authorization only to API calls."""
        ctx = _Context()
        adapter = rawvault.feeds.sg_acra_col2.ADAPTER
        target = adapter.discover(ctx)[0]
        self.assertNotIn("Signature", target.url)
        resolved = adapter.resolve(ctx, target)
        self.assertEqual(resolved.url, _TICKET)
        self.assertIsNone(resolved.headers)
        self.assertEqual(len(ctx.requests), 4)
        for _, headers in ctx.requests:
            self.assertEqual(headers, {"X-API-Key": "fixture-value"})

    def test_reject_other_storage_bucket(self) -> None:
        """Constrain signed targets to the confirmed government bucket."""
        ctx = _Context(
            ticket=_TICKET.replace("table-downloads-ingest", "other")
        )
        adapter = rawvault.feeds.sg_acra_col2.ADAPTER
        target = adapter.discover(ctx)[0]
        with self.assertRaisesRegex(ValueError, "Unexpected ACRA signed"):
            adapter.resolve(ctx, target)


def test_idle_collection_uses_one_request(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run the worker against 27 known versions without requesting tickets."""
    fixture = _Context()
    adapter = rawvault.feeds.sg_acra_col2.ADAPTER
    targets = adapter.discover(fixture)
    urls: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        if str(request.url) != fixture.config.discovery_url:
            raise AssertionError("Idle collection requested a download ticket")
        return httpx.Response(
            200,
            json={"code": 0, "data": {"datasetMetadata": fixture.partitions}},
        )

    scoped_client = rawvault.net.ScopedHttpClient

    def client(
        settings: rawvault.config.Settings,
        feed: rawvault.config.FeedConfig,
        *,
        rate_per_second: float | None = None,
    ) -> rawvault.net.ScopedHttpClient:
        return scoped_client(
            settings,
            feed,
            rate_per_second=rate_per_second,
            transport=httpx.MockTransport(respond),
            resolve=lambda _: ("93.184.216.34",),
        )

    monkeypatch.setattr(rawvault.net, "ScopedHttpClient", client)
    monkeypatch.setattr(
        rawvault.registry, "load", lambda *_: (fixture.config, adapter)
    )
    monkeypatch.setattr(
        rawvault.config, "load_settings", lambda _: fixture.settings
    )
    previous = tuple(
        rawvault.contracts.FeedStateSnapshot(
            resource_id=target.resource_id,
            last_upstream_version=target.upstream_version,
            last_url=target.url,
            last_sha256="0" * 64,
            last_size=100,
        )
        for target in targets
    )
    outcome = rawvault.worker._process(
        tmp_path,
        fixture.config.feed_id,
        tmp_path,
        rawvault.worker.Request(cadence="monthly", state=previous),
    )
    check = unittest.TestCase()
    check.assertEqual(urls, [fixture.config.discovery_url])
    check.assertEqual(
        [obs.status for obs in outcome.observations], ["unchanged"] * 27
    )
