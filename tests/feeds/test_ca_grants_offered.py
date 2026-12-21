"""Test California CKAN discovery using synthetic resource metadata."""

import json
import pathlib
import unittest
import unittest.mock

import rawvault.config
import rawvault.feeds.ca_grants_offered


def test_publisher_fallback_preserves_vintage() -> None:
    """Read an official fallback if primary metadata is unavailable."""
    check = unittest.TestCase()
    root = pathlib.Path(__file__).resolve().parents[2]
    fixture = root / "tests/fixtures/ca_grants_offered/resource.json"
    response = json.loads(fixture.read_text(encoding="utf-8"))
    ctx = unittest.mock.Mock()
    ctx.config = rawvault.config.load_feeds(root)["ca_grants_offered"]
    ctx.get_json.side_effect = [ValueError("synthetic failure"), response]
    ctx.join_url.side_effect = lambda base, link: link
    (target,) = rawvault.feeds.ca_grants_offered.ADAPTER.discover(ctx)
    check.assertEqual(target.upstream_version, "2025-01-01T00:00:00Z")
    check.assertEqual(target.format, "csv")
    check.assertEqual(
        ctx.get_json.call_args_list,
        [
            unittest.mock.call(ctx.config.discovery_url),
            unittest.mock.call(ctx.config.options["fallback_url"]),
        ],
    )
