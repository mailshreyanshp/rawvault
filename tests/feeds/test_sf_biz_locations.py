"""Verify San Francisco's dataset timestamp, host, and location key."""

import json
import pathlib
import unittest
import unittest.mock

import rawvault.config
import rawvault.contracts
import rawvault.feeds.sf_biz_locations

_FIXTURES = pathlib.Path("tests/fixtures/sf_biz_locations")


def test_san_francisco_snapshot_uses_rows_timestamp() -> None:
    """An unchanged rowsUpdatedAt allows the worker to skip this CSV."""
    context = unittest.mock.Mock(spec=rawvault.contracts.FeedContext)
    context.config = rawvault.config.load_feeds(pathlib.Path.cwd())[
        "sf_biz_locations"
    ]
    context.get_json.return_value = json.loads(
        (_FIXTURES / "view.json").read_text(encoding="utf-8")
    )
    adapter = rawvault.feeds.sf_biz_locations.ADAPTER
    target = adapter.discover(context)[0]
    check = unittest.TestCase()
    check.assertTrue(target.skip_unchanged)
    check.assertEqual(target.upstream_version, "1770000001")
    check.assertTrue(target.url.startswith("https://data.sf.gov/"))
    check.assertTrue(
        adapter.post_check(context, target, _FIXTURES / "export.csv").accepted
    )
    context.get_json.assert_called_once_with(context.config.discovery_url)
