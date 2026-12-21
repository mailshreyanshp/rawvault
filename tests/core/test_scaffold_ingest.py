"""Archive synthetic pages through a newly scaffolded feed."""

import pathlib
import shutil
import unittest

import httpx
import pytest
import typer.testing

import rawvault.catalog
import rawvault.cli
import rawvault.config
import rawvault.net
import rawvault.runner
import rawvault.scaffold
import rawvault.worker

_ROOT = pathlib.Path(__file__).resolve().parents[2]


def _response(request: httpx.Request) -> httpx.Response:
    if request.url.path in {"/a.csv", "/b.csv"}:
        return httpx.Response(200, content=b"id,test\n1,synthetic\n")
    if request.url.params.get("page") == "2":
        return httpx.Response(
            200, json={"items": [{"id": "page-b", "url": "/b.csv"}]}
        )
    return httpx.Response(
        200,
        json={
            "items": [{"id": "page-a", "url": "/a.csv"}],
            "next": "/sample.csv?page=2",
        },
    )


def test_paged_adapter_archives_new_feed(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Create a feed through the CLI and archive mock pages through the CAS."""
    for relative in (
        "config/settings.yaml",
        "config/feeds/_template.yaml",
        "src/rawvault/feeds/_template.py",
    ):
        destination = tmp_path / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(_ROOT / relative, destination)
    for index in range(8):
        rawvault.scaffold.new_feed(tmp_path, f"offline_{index}")
    cli = typer.testing.CliRunner()
    args = ["--root", str(tmp_path)]
    result = cli.invoke(
        rawvault.cli.app,
        [*args, "new-feed", "synthetic_archive", "--pattern", "paginated_api"],
    )
    check = unittest.TestCase()
    check.assertEqual(result.exit_code, 0, result.output)
    config = tmp_path / "config/feeds/synthetic_archive.yaml"
    text = config.read_text(encoding="utf-8").replace(
        'api_authorized: ""', "api_authorized: Synthetic offline fixture"
    )
    config.write_text(text, encoding="utf-8")

    client_class = rawvault.net.ScopedHttpClient

    def client(
        settings: rawvault.config.Settings,
        feed: rawvault.config.FeedConfig,
        *,
        rate_per_second: float | None = None,
    ) -> rawvault.net.ScopedHttpClient:
        return client_class(
            settings,
            feed,
            rate_per_second=rate_per_second,
            transport=httpx.MockTransport(_response),
            resolve=lambda _: ("93.184.216.34",),
            sleep=lambda _: None,
        )

    def process(
        root: pathlib.Path,
        settings: rawvault.config.Settings,
        feed: rawvault.config.FeedConfig,
        staging: pathlib.Path,
        request: rawvault.worker.Request,
    ) -> rawvault.worker.Outcome:
        return rawvault.worker._process(root, feed.feed_id, staging, request)

    monkeypatch.delenv("VAULT_STORAGE_MODE", raising=False)
    monkeypatch.setattr(rawvault.net, "ScopedHttpClient", client)
    monkeypatch.setattr(rawvault.runner, "_worker", process)
    result = cli.invoke(
        rawvault.cli.app, [*args, "run", "--feed", "synthetic_archive"]
    )
    check.assertEqual(result.exit_code, 0, result.output)
    vault = tmp_path / "data"
    states = rawvault.catalog.read_state(vault, "synthetic_archive")
    check.assertEqual(set(states), {"page-a", "page-b"})
    check.assertEqual(
        states["page-a"].last_sha256, states["page-b"].last_sha256
    )
    check.assertEqual(len(rawvault.catalog.blobs(vault)), 1)
    result = cli.invoke(
        rawvault.cli.app, [*args, "verify-vault", "--full-hash"]
    )
    check.assertEqual(result.exit_code, 0, result.output)
