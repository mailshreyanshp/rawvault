"""Exercise safe adapter loading, strict declarations, and extensibility."""

import collections.abc
import pathlib
import shutil
import unittest
import urllib.parse

import pytest

import rawvault.config
import rawvault.contracts
import rawvault.registry
import rawvault.scaffold

_ROOT = pathlib.Path(__file__).parents[2]


class _SyntheticContext:
    def __init__(self, feed: rawvault.config.FeedConfig) -> None:
        self.config = feed
        self.settings = rawvault.config.Settings()
        self.profile: str | None = None
        self.requested: list[str] = []

    def get_json(
        self,
        url: str,
        *,
        headers: collections.abc.Mapping[str, str] | None = None,
    ) -> object:
        self.requested.append(url)
        if len(self.requested) == 1:
            return {
                "items": [{"id": "synthetic-a", "url": "/a.csv"}],
                "next": "/sample.csv?page=2",
            }
        return {"items": [{"id": "synthetic-b", "url": "/b.csv"}]}

    def get_text(
        self,
        url: str,
        *,
        headers: collections.abc.Mapping[str, str] | None = None,
        robots: bool = True,
    ) -> str:
        raise RuntimeError("Unexpected HTML discovery")

    def join_url(self, base: str, url: str) -> str:
        return urllib.parse.urljoin(base, url)

    def env(self, name: str) -> str | None:
        return None

    def state(
        self, resource_id: str
    ) -> rawvault.contracts.FeedStateSnapshot | None:
        return None


def _templates(root: pathlib.Path) -> None:
    for relative in (
        "config/feeds/_template.yaml",
        "src/rawvault/feeds/_template.py",
    ):
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(_ROOT / relative, target)


def test_ninth_feed_paginates_without_core_changes(
    tmp_path: pathlib.Path,
) -> None:
    """Scaffold a ninth feed, then load, paginate, and resolve it."""
    _templates(tmp_path)
    for index in range(8):
        rawvault.scaffold.new_feed(tmp_path, f"synthetic_{index}")
    config_path, adapter_path = rawvault.scaffold.new_feed(
        tmp_path, "synthetic_paged", "paginated_api"
    )
    check = unittest.TestCase()
    check.assertEqual(len(rawvault.registry.discover(tmp_path)), 9)
    feed, adapter = rawvault.registry.load(tmp_path, "synthetic_paged")
    context = _SyntheticContext(feed)
    targets = list(adapter.discover(context))
    check.assertEqual(
        [target.resource_id for target in targets],
        ["synthetic-a", "synthetic-b"],
    )
    check.assertEqual(
        context.requested,
        [
            "https://example.org/sample.csv",
            "https://example.org/sample.csv?page=2",
        ],
    )
    check.assertEqual(
        adapter.resolve(context, targets[1]).url, "https://example.org/b.csv"
    )
    check.assertTrue(
        adapter.post_check(context, targets[1], adapter_path).accepted
    )
    with pytest.raises(FileExistsError):
        rawvault.scaffold.new_feed(tmp_path, "synthetic_paged")
    check.assertTrue(config_path.is_file())


@pytest.mark.parametrize(
    "source",
    [
        "import boto3\n",
        "import botocore\n",
        "import sqlite3\n",
        "import subprocess\n",
        "import shutil\n",
        "import socket\n",
        "import urllib.parse\n",
        "import requests\n",
        "import httpx\n",
        "import rawvault.storage.local\n",
        "import rawvault.catalog\n",
        "import rawvault.runner\n",
        "import rawvault.alerts\n",
        "import rawvault.feeds.other\n",
        "eval('1')\n",
        "exec('1')\n",
        "os.system('false')\n",
        "os.remove('sentinel')\n",
        "os.unlink('sentinel')\n",
        "from rawvault.contracts import FetchTarget\n",
        "__import__('socket')\n",
    ],
)
def test_rogue_adapter_rejected(tmp_path: pathlib.Path, source: str) -> None:
    """Reject direct network and process access before importing an adapter."""
    _templates(tmp_path)
    _, adapter_path = rawvault.scaffold.new_feed(tmp_path, "synthetic_rogue")
    adapter_path.write_text(source, encoding="utf-8")
    with pytest.raises(rawvault.registry.RegistryError):
        rawvault.registry.load(tmp_path, "synthetic_rogue")


def test_strict_yaml_and_host_boundaries(tmp_path: pathlib.Path) -> None:
    """Reject duplicates, type coercion, escaped hosts, and secret overlaps."""
    _templates(tmp_path)
    declaration, _ = rawvault.scaffold.new_feed(tmp_path, "synthetic_config")
    original = declaration.read_text(encoding="utf-8")
    for invalid in (
        original + "change_warn_hours: 100\n",
        original.replace("change_warn_hours: 72", 'change_warn_hours: "72"'),
        original.replace(
            "max_probe_interval_hours: 24", "max_probe_interval_hours: 5"
        ),
        original.replace(
            "probe_backoff_factor: 1.5", "probe_backoff_factor: 0.9"
        ),
        original.replace(
            "backstop_full_fetch_hours: null", "backstop_full_fetch_hours: 2.5"
        ),
        original.replace("example.org/sample", "example.org.other.net/sample"),
        original + "required_env_vars: [VAULT_CLOUD_SECRET_ACCESS_KEY]\n",
    ):
        declaration.write_text(invalid, encoding="utf-8")
        with pytest.raises(rawvault.config.ConfigError):
            rawvault.registry.discover(tmp_path)
    declaration.write_text(original, encoding="utf-8")
    feed = rawvault.registry.discover(tmp_path)["synthetic_config"]
    check = unittest.TestCase()
    check.assertTrue(feed.allows_host("EXAMPLE.ORG."))
    check.assertFalse(feed.allows_host("example.org.other.net"))
