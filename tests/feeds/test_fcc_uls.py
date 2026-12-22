"""Verify scoped ULS discovery and counts-only handling offline."""

import pathlib
import unittest
import unittest.mock
import urllib.parse
import zipfile

import rawvault.config
import rawvault.contracts
import rawvault.feeds.fcc_uls

_ROOT = pathlib.Path(__file__).parents[2]
_FIXTURES = _ROOT / "tests/fixtures/fcc_uls"


def _context(profile: str) -> unittest.mock.Mock:
    config = rawvault.config.load_feeds(_ROOT)["fcc_uls"]
    context = unittest.mock.Mock(spec=rawvault.contracts.FeedContext)
    context.config = config
    context.profile = profile
    page = "complete.html" if profile == "complete" else "daily.html"
    context.get_text.return_value = (_FIXTURES / page).read_text(
        encoding="utf-8"
    )
    context.join_url.side_effect = urllib.parse.urljoin
    return context


def test_daily_only_selects_allowlisted_basenames() -> None:
    """Reject duplicates, traversal, foreign hosts, and unwanted licenses."""
    case = unittest.TestCase()
    ctx = _context("delta")
    targets = tuple(rawvault.feeds.fcc_uls.ADAPTER.discover(ctx))
    case.assertEqual(
        [target.resource_id for target in targets],
        ["daily/l_mw_mon.zip", "daily/l_pg_tue.zip"],
    )
    case.assertEqual(targets[0].max_bytes, 16_777_216)
    case.assertIn("daily_delta", targets[0].tags)
    case.assertEqual(
        rawvault.feeds.fcc_uls.ADAPTER.resolve(ctx, targets[0]).url,
        "https://data.fcc.gov/download/pub/uls/daily/l_mw_mon.zip",
    )


def test_weekly_uses_complete_basenames() -> None:
    """Read the separate complete index and preserve case in source URLs."""
    case = unittest.TestCase()
    ctx = _context("complete")
    targets = tuple(rawvault.feeds.fcc_uls.ADAPTER.discover(ctx))
    case.assertEqual(
        [target.resource_id for target in targets],
        ["complete/l_lmbcast.zip", "complete/l_micro.zip"],
    )
    case.assertTrue(targets[0].url.endswith("/complete/l_LMbcast.zip"))
    case.assertIn("weekly_complete", targets[0].tags)
    case.assertEqual(targets[0].max_bytes, 805_306_368)
    ctx.get_text.assert_called_once_with(
        "https://data.fcc.gov/download/pub/uls/complete/"
    )


def test_counts_only_and_entity_member_tags(tmp_path: pathlib.Path) -> None:
    """Tag empty deltas and EN archives without reading entity record data."""
    case = unittest.TestCase()
    ctx = _context("delta")
    adapter = rawvault.feeds.fcc_uls.ADAPTER
    target = next(iter(adapter.discover(ctx)))
    path = tmp_path / "synthetic.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("counts", "HD|0\nEN|0\n")
    result = adapter.post_check(ctx, target, path)
    case.assertEqual(result.tags, ("empty_delta",))
    case.assertTrue(result.expect_size_drop)
    complete = _context("complete")
    complete_target = next(iter(adapter.discover(complete)))
    case.assertFalse(
        adapter.post_check(complete, complete_target, path).accepted
    )
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr("EN.dat", b"")
    case.assertEqual(
        adapter.post_check(ctx, target, path).tags,
        ("contains_en_mailing_addresses",),
    )
