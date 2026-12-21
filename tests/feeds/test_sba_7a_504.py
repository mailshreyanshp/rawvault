"""Check SBA resource selection and HTML fallback with synthetic metadata."""

import json
import pathlib
import unittest
import unittest.mock
import urllib.parse

import rawvault.config
import rawvault.contracts
import rawvault.feeds.sba_7a_504

_ROOT = pathlib.Path(__file__).resolve().parents[2]
_FIXTURES = _ROOT / "tests/fixtures/sba_7a_504"


def _context() -> unittest.mock.Mock:
    context = unittest.mock.Mock(spec=rawvault.contracts.FeedContext)
    context.config = rawvault.config.load_feeds(_ROOT)["sba_7a_504"]
    context.join_url.side_effect = urllib.parse.urljoin
    return context


def test_sba_preserves_ckan_release_vintage() -> None:
    """Use the chosen CSV from CKAN and preserve the title's vintage."""
    context = _context()
    context.get_json.return_value = json.loads(
        (_FIXTURES / "discovery.json").read_text(encoding="utf-8")
    )
    adapter = rawvault.feeds.sba_7a_504.ADAPTER
    (target,) = adapter.discover(context)
    check = unittest.TestCase()
    check.assertEqual(target.resource_id, "7a-fy2020-present")
    check.assertEqual(target.upstream_version, "January 1, 2020")
    check.assertEqual(target.url, "https://data.sba.gov/synthetic-api.csv")
    context.get_text.assert_not_called()


def test_sba_falls_back_to_html_when_ckan_is_unavailable() -> None:
    """Use the right official lookup and ignore the other program's file."""
    context = _context()
    context.get_json.side_effect = ValueError("Synthetic metadata unavailable")
    context.get_text.return_value = (_FIXTURES / "discovery.html").read_text(
        encoding="utf-8"
    )
    adapter = rawvault.feeds.sba_7a_504.ADAPTER
    (target,) = adapter.discover(context)
    check = unittest.TestCase()
    check.assertEqual(target.upstream_version, "April 1, 2020")
    check.assertTrue(target.url.endswith("/synthetic-current.csv"))
    check.assertEqual(adapter.resolve(context, target).url, target.url)
    context.get_text.assert_called_once_with(context.config.discovery_url)
