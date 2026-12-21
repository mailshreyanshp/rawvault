"""Check the daily charity table allowlist and preservation caveats."""

import pathlib
import unittest
import unittest.mock
import urllib.parse
import zipfile

import pytest

import rawvault.config
import rawvault.contracts
import rawvault.feeds.uk_charity_commission

_ROOT = pathlib.Path(__file__).resolve().parents[2]
_FIXTURES = _ROOT / "tests/fixtures/uk_charity_commission"


def _context() -> unittest.mock.Mock:
    context = unittest.mock.Mock(spec=rawvault.contracts.FeedContext)
    context.config = rawvault.config.load_feeds(_ROOT)["uk_charity_commission"]
    context.get_text.return_value = (_FIXTURES / "discovery.html").read_text(
        encoding="utf-8"
    )
    context.join_url.side_effect = urllib.parse.urljoin
    return context


def test_charity_default_and_json_archive_check(tmp_path: pathlib.Path) -> None:
    """Choose only the charity JSON ZIP and require an actual JSON member."""
    context = _context()
    adapter = rawvault.feeds.uk_charity_commission.ADAPTER
    (target,) = adapter.discover(context)
    check = unittest.TestCase()
    check.assertEqual(target.resource_id, "charity")
    check.assertIn("/json/", target.url)
    check.assertEqual(
        context.config.pii_classification,
        "contains_public_register_personal_names",
    )
    path = tmp_path / "fixture.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("synthetic.txt", "id\n0\n")
    check.assertFalse(adapter.post_check(context, target, path).accepted)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("synthetic.json", '[{"id": 0}]')
    check.assertTrue(adapter.post_check(context, target, path).accepted)


def test_charity_configures_multiple_tables() -> None:
    """Select all requested tables and fail when one disappears."""
    context = _context()
    adapter = rawvault.feeds.uk_charity_commission.ADAPTER
    context.config = context.config.model_copy(
        update={"options": {"tables": ("charity", "charity_policy")}}
    )
    check = unittest.TestCase()
    check.assertEqual(
        tuple(target.resource_id for target in adapter.discover(context)),
        ("charity", "charity_policy"),
    )
    context.get_text.return_value = (
        '<a href="/data/json/publicextract.charity.zip">'
    )
    with pytest.raises(ValueError, match="missing"):
        adapter.discover(context)
