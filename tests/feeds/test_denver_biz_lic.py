"""Verify Denver's publication timestamp, export, and business key."""

import json
import pathlib
import unittest
import unittest.mock

import rawvault.config
import rawvault.contracts
import rawvault.feeds.denver_biz_lic

_FIXTURES = pathlib.Path("tests/fixtures/denver_biz_lic")


def test_denver_snapshot_uses_rows_timestamp() -> None:
    """Keep the full export separate from the lightweight metadata lookup."""
    context = unittest.mock.Mock(spec=rawvault.contracts.FeedContext)
    context.config = rawvault.config.load_feeds(pathlib.Path.cwd())[
        "denver_biz_lic"
    ]
    context.get_json.return_value = json.loads(
        (_FIXTURES / "view.json").read_text(encoding="utf-8")
    )
    adapter = rawvault.feeds.denver_biz_lic.ADAPTER
    target = adapter.discover(context)[0]
    check = unittest.TestCase()
    check.assertTrue(target.skip_unchanged)
    check.assertEqual(target.upstream_version, "1770000002")
    check.assertTrue(target.url.startswith("https://data.colorado.gov/"))
    check.assertTrue(
        adapter.post_check(context, target, _FIXTURES / "export.csv").accepted
    )
    context.get_json.assert_called_once_with(context.config.discovery_url)
