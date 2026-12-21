"""Test openFDA bulk allowlisting using a synthetic inventory."""

import json
import pathlib
import unittest
import unittest.mock

import rawvault.config
import rawvault.discovery
import rawvault.feeds.openfda


def test_exclude_event_and_preserve_partition_identity() -> None:
    """Keep only requested datasets and retain the export vintage."""
    check = unittest.TestCase()
    root = pathlib.Path(__file__).resolve().parents[2]
    fixture = root / "tests/fixtures/openfda/inventory.json"
    original = rawvault.config.load_feeds(root)["openfda"]
    check.assertNotIn(
        "drug/event", rawvault.discovery.items(original.options["datasets"])
    )
    ctx = unittest.mock.Mock()
    ctx.config = original.model_copy(
        update={"options": {"datasets": ("drug/shortages",)}}
    )
    ctx.get_json.return_value = json.loads(fixture.read_text(encoding="utf-8"))
    (target,) = rawvault.feeds.openfda.ADAPTER.discover(ctx)
    check.assertEqual(target.resource_id, "drug/shortages/sample.json.zip")
    check.assertEqual(target.upstream_version, "2025-01-01")
    check.assertTrue(target.url.startswith("https://download.open.fda.gov/"))
