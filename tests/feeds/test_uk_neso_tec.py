"""Verify dated NESO links are resolved from synthetic CKAN metadata."""

import json
import pathlib
import unittest
import unittest.mock
import urllib.parse

import rawvault.config
import rawvault.contracts
import rawvault.feeds.uk_neso_tec

_FIXTURE = pathlib.Path("tests/fixtures/uk_neso_tec/package.json")


def test_register_path_and_resource_fallback() -> None:
    """Use package path first and CKAN resource URL when path is absent."""
    context = unittest.mock.Mock(spec=rawvault.contracts.FeedContext)
    context.config = rawvault.config.load_feeds(pathlib.Path.cwd())[
        "uk_neso_tec"
    ]
    context.join_url.side_effect = urllib.parse.urljoin
    packet = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    context.get_json.return_value = packet
    adapter = rawvault.feeds.uk_neso_tec.ADAPTER
    target = adapter.discover(context)[0]
    check = unittest.TestCase()
    check.assertEqual(
        target.url, "https://api.neso.energy/fixture/current-register.csv"
    )
    check.assertEqual(target.upstream_version, "2026-01-01T00:00:00")
    check.assertTrue(target.skip_unchanged)
    check.assertTrue(
        adapter.post_check(
            context, target, _FIXTURE.with_name("export.csv")
        ).accepted
    )
    resource = packet["result"]["resources"][0]
    resource["url"] = resource.pop("path")
    context.get_json.side_effect = [
        packet,
        {"success": True, "result": resource},
    ]
    check.assertEqual(adapter.discover(context)[0], target)
    check.assertEqual(
        context.get_json.call_args.args[0],
        context.config.options["fallback_url"],
    )
