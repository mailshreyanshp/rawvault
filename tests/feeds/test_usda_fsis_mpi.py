"""Verify both USDA archive targets without public network access."""

import pathlib
import unittest
import unittest.mock
import urllib.parse

import rawvault.config
import rawvault.contracts
import rawvault.feeds.usda_fsis_mpi

_FIXTURE = pathlib.Path("tests/fixtures/usda_fsis_mpi/directory.html")


def test_active_and_inactive_directory_targets() -> None:
    """Resolve the rolling CSV and retain the independent active JSON."""
    context = unittest.mock.Mock(spec=rawvault.contracts.FeedContext)
    context.config = rawvault.config.load_feeds(pathlib.Path.cwd())[
        "usda_fsis_mpi"
    ]
    context.get_text.return_value = _FIXTURE.read_text(encoding="utf-8")
    context.join_url.side_effect = urllib.parse.urljoin
    active, inactive = rawvault.feeds.usda_fsis_mpi.ADAPTER.discover(context)
    check = unittest.TestCase()
    check.assertEqual(active.format, "json")
    check.assertTrue(active.url.endswith("/fsis/api/establishments/mpi"))
    check.assertEqual(inactive.format, "csv")
    check.assertEqual(
        inactive.url,
        "https://www.fsis.usda.gov/fixtures/inactive-mpi-latest.csv",
    )
    context.get_text.assert_called_once_with(context.config.discovery_url)
