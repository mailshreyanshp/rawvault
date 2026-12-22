"""Test keyed GIE pagination and window bounds using synthetic JSON."""

import datetime
import json
import pathlib
import unittest
import unittest.mock
import urllib.parse

import rawvault.config
import rawvault.contracts
import rawvault.feeds.gie_agsi_alsi

_FIXTURE = pathlib.Path("tests/fixtures/gie_agsi_alsi/page.json")


def test_gie_key_gate_and_pages(tmp_path: pathlib.Path) -> None:
    """Gate discovery on the key and apply the same date window to both APIs."""
    context = unittest.mock.Mock(spec=rawvault.contracts.FeedContext)
    feed = rawvault.config.load_feeds(pathlib.Path.cwd())["gie_agsi_alsi"]
    context.config = feed
    packet = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    day = datetime.datetime.now(datetime.UTC).date() - datetime.timedelta(
        days=1
    )
    packet["data"][0]["gasDayStart"] = day.isoformat()
    context.get_json.return_value = packet
    adapter = rawvault.feeds.gie_agsi_alsi.ADAPTER
    check = unittest.TestCase()
    check.assertFalse(feed.is_enabled({}))
    check.assertTrue(feed.is_enabled({"GIE_API_KEY": "fixture"}))
    context.env.return_value = None
    with check.assertRaisesRegex(ValueError, "requires an API key"):
        tuple(adapter.discover(context))
    context.get_json.assert_not_called()
    context.env.return_value = "fixture"
    targets = tuple(adapter.discover(context))
    check.assertEqual(
        [item.resource_id for item in targets],
        ["agsi/page-1", "agsi/page-2", "alsi/page-1", "alsi/page-2"],
    )
    for item in targets:
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(item.url).query)
        first = datetime.date.fromisoformat(query["from"][0])
        last = datetime.date.fromisoformat(query["to"][0])
        check.assertEqual((last - first).days + 1, 30)
        check.assertEqual(
            adapter.resolve(context, item).headers, {"x-key": "fixture"}
        )
        check.assertNotIn("fixture", item.url)
    check.assertEqual(context.get_json.call_count, 2)
    stage = tmp_path / "page.json"
    stage.write_text(json.dumps(packet), encoding="utf-8")
    check.assertTrue(adapter.post_check(context, targets[0], stage).accepted)
    packet["data"][0]["gasDayStart"] = str(day - datetime.timedelta(days=35))
    stage.write_text(json.dumps(packet), encoding="utf-8")
    with check.assertRaisesRegex(ValueError, "out-of-window gas day"):
        adapter.post_check(context, targets[0], stage)
