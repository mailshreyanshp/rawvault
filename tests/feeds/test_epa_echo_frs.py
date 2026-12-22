"""Check EPA dynamic discovery and strict archive size caps."""

import pathlib
import unittest
import unittest.mock
import urllib.parse

import pytest

import rawvault.config
import rawvault.contracts
import rawvault.feeds.epa_echo_frs

_ROOT = pathlib.Path(__file__).parents[2]
_FIXTURES = _ROOT / "tests/fixtures/epa_echo_frs"


def test_epa_archives_are_discovered_with_individual_caps() -> None:
    """Archive both expected datasets under their own limits."""
    context = unittest.mock.Mock(spec=rawvault.contracts.FeedContext)
    context.config = rawvault.config.load_feeds(_ROOT)["epa_echo_frs"]
    context.get_text.return_value = (_FIXTURES / "discovery.html").read_text(
        encoding="utf-8"
    )
    context.join_url.side_effect = urllib.parse.urljoin
    adapter = rawvault.feeds.epa_echo_frs.ADAPTER
    echo, frs = adapter.discover(context)
    check = unittest.TestCase()
    check.assertEqual(
        echo.url, "https://echo.epa.gov/fixtures/current-exporter.zip"
    )
    check.assertEqual(frs.url, "https://echo.epa.gov/fixtures/current-frs.zip")
    check.assertEqual(
        (echo.max_bytes, frs.max_bytes), (734_003_200, 629_145_600)
    )
    check.assertTrue(context.config.enabled)
    check.assertEqual(context.config.min_probe_interval_hours, 24)
    check.assertEqual(context.config.max_probe_interval_hours, 72)
    check.assertFalse(context.config.license_review_required)
    check.assertEqual(context.config.pii_classification, "review_required")
    context.get_text.return_value = (
        '<a href="/echo.zip">ECHO Exporter (ZIP)</a>'
    )
    with pytest.raises(ValueError, match="one distinct link"):
        adapter.discover(context)
