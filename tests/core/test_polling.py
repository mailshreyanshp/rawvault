"""Exercise conditional polling, backstop verification and ledger retention."""

import hashlib
import json
import pathlib
import unittest

import httpx
import pytest
import typer.testing
import yaml

import rawvault.catalog
import rawvault.cli
import rawvault.config
import rawvault.contracts
import rawvault.feeds._template
import rawvault.ledger
import rawvault.net
import rawvault.registry
import rawvault.runner
import rawvault.storage.local
import rawvault.worker

_ROOT = pathlib.Path(__file__).parents[2]
_URL = "https://records.example/data.csv"
_OLD_CONTENT = b"id,value\n1,one\n"
_OLD_TIME = "2025-01-01T00:00:00+00:00"


class _Origin:
    def __init__(self) -> None:
        self.content = _OLD_CONTENT
        self.etag = '"first"'
        self.methods: list[str] = []

    def respond(self, request: httpx.Request) -> httpx.Response:
        self.methods.append(request.method)
        if request.headers.get("if-none-match"):
            raise AssertionError("HEAD and forced GET must be unconditional")
        return httpx.Response(
            200,
            headers={
                "etag": self.etag,
                "content-length": str(len(self.content)),
            },
            content=self.content if request.method == "GET" else b"",
        )


def _feed(backstop: float | None = None) -> rawvault.config.FeedConfig:
    return rawvault.config.FeedConfig(
        feed_id="synthetic_poll",
        pattern="direct_file",
        discovery_url=_URL,
        allowed_hosts=("records.example",),
        probe_head=True,
        backstop_full_fetch_hours=backstop,
        license="Synthetic test data",
    )


@pytest.fixture()
def origin(monkeypatch: pytest.MonkeyPatch) -> _Origin:
    """Route the normal worker and controller through a private fake origin."""
    upstream = _Origin()

    def worker(
        root: pathlib.Path,
        settings: rawvault.config.Settings,
        feed: rawvault.config.FeedConfig,
        staging: pathlib.Path,
        request: rawvault.worker.Request,
    ) -> rawvault.worker.Outcome:
        with rawvault.net.ScopedHttpClient(
            settings,
            feed,
            transport=httpx.MockTransport(upstream.respond),
            resolve=lambda _: ("93.184.216.34",),
            sleep=lambda _: None,
        ) as client:
            context = rawvault.worker.Context(settings, feed, request, client)
            observation = rawvault.worker._download(
                context,
                client,
                rawvault.feeds._template.ADAPTER,
                request,
                rawvault.contracts.FetchTarget("resource", _URL, "csv"),
                staging / "0.part",
            )
        return rawvault.worker.Outcome(observations=(observation,))

    monkeypatch.delenv("VAULT_STORAGE_MODE", raising=False)
    monkeypatch.setattr(rawvault.runner, "_worker", worker)
    return upstream


def _run(
    vault: pathlib.Path, feed: rawvault.config.FeedConfig
) -> rawvault.ledger.RunEvent:
    return rawvault.runner.run(
        vault,
        vault,
        rawvault.config.Settings(min_free_bytes=0),
        feed,
        rawvault.worker.Request(),
    )


def test_head_skips_and_changed_validator_commits(
    tmp_path: pathlib.Path, origin: _Origin
) -> None:
    """Skip a matching HEAD, then archive a changed tag and equal-size body."""
    check = unittest.TestCase()
    feed = _feed()
    first = _run(tmp_path, feed)
    skip = _run(tmp_path, feed)
    check.assertEqual(origin.methods, ["GET", "HEAD"])
    check.assertEqual(skip.observations[0].status, "unchanged")
    check.assertIn("probe:head", skip.observations[0].tags)
    check.assertFalse((tmp_path / rawvault.ledger.event_key(skip)).exists())
    check.assertEqual(len(rawvault.catalog.blobs(tmp_path)), 1)
    state = rawvault.catalog.read_state(tmp_path, feed.feed_id)["resource"]
    check.assertEqual(state.last_checked_at, first.finished_at)
    check.assertEqual(state.last_changed_at, first.finished_at)

    origin.etag = '"second"'
    origin.content = b"id,value\n1,two\n"
    changed = _run(tmp_path, feed)
    check.assertEqual(origin.methods, ["GET", "HEAD", "HEAD", "GET"])
    check.assertEqual(changed.observations[0].status, "archived")
    check.assertTrue((tmp_path / rawvault.ledger.event_key(changed)).exists())
    check.assertEqual(len(rawvault.catalog.blobs(tmp_path)), 2)
    current = rawvault.catalog.read_state(tmp_path, feed.feed_id)["resource"]
    check.assertEqual(current.last_changed_at, changed.finished_at)


def _seed(vault: pathlib.Path, feed: rawvault.config.FeedConfig) -> str:
    digest = hashlib.sha256(_OLD_CONTENT).hexdigest()
    source = vault / "fixture.csv"
    source.write_bytes(_OLD_CONTENT)
    rawvault.storage.local.LocalCASBackend(vault).put_file(
        source, digest, len(_OLD_CONTENT)
    )
    rawvault.ledger.append(
        vault,
        rawvault.ledger.RunEvent(
            feed_id=feed.feed_id,
            run_id="existing",
            started_at=_OLD_TIME,
            finished_at=_OLD_TIME,
            status="ok",
            observations=(
                rawvault.ledger.Observation(
                    resource_id="resource",
                    url=_URL,
                    status="archived",
                    sha256=digest,
                    size=len(_OLD_CONTENT),
                    etag='"first"',
                    validator_scope=rawvault.net.validator_scope(_URL),
                ),
            ),
        ),
    )
    return digest


def test_expired_backstop_hashes_without_duplicate_blob(
    tmp_path: pathlib.Path, origin: _Origin
) -> None:
    """Hash identical bytes unconditionally and advance only the check time."""
    check = unittest.TestCase()
    feed = _feed(backstop=24.0)
    digest = _seed(tmp_path, feed)
    result = _run(tmp_path, feed)
    check.assertEqual(origin.methods, ["GET"])
    check.assertEqual(result.observations[0].status, "verified")
    check.assertEqual(result.observations[0].sha256, digest)
    check.assertEqual(
        rawvault.catalog.blobs(tmp_path), ((digest, len(_OLD_CONTENT)),)
    )
    state = rawvault.catalog.freshness(tmp_path)[0]
    check.assertEqual(state["last_changed_at"], _OLD_TIME)
    check.assertEqual(state["last_checked_at"], result.finished_at)
    check.assertEqual(state["last_full_fetch_at"], result.finished_at)


def test_one_durable_unchanged_check_per_utc_day(
    tmp_path: pathlib.Path, origin: _Origin
) -> None:
    """Checkpoint today's first cheap match and discard a same-day repeat."""
    check = unittest.TestCase()
    feed = _feed()
    _seed(tmp_path, feed)
    first = _run(tmp_path, feed)
    second = _run(tmp_path, feed)
    check.assertEqual(origin.methods, ["HEAD", "HEAD"])
    check.assertTrue((tmp_path / rawvault.ledger.event_key(first)).exists())
    check.assertFalse((tmp_path / rawvault.ledger.event_key(second)).exists())
    state = rawvault.catalog.freshness(tmp_path)[0]
    check.assertEqual(state["last_checked_at"], first.finished_at)
    check.assertEqual(state["last_changed_at"], _OLD_TIME)


def test_empty_feed_matrix_is_guarded(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep every planner's ingest job conditional on a nonempty matrix."""
    check = unittest.TestCase()
    cli = typer.testing.CliRunner()
    monkeypatch.setattr(rawvault.registry, "discover", lambda _: {})
    for cadence in ("daily", "weekly", "monthly"):
        filename = _ROOT / f".github/workflows/schedule-{cadence}.yml"
        doc = yaml.safe_load(filename.read_text(encoding="utf-8"))
        step = next(
            step
            for step in doc["jobs"]["plan"]["steps"]
            if step.get("id") == "matrix"
        )
        check.assertIn("length > 0", step["run"])
        check.assertEqual(
            doc["jobs"]["ingest"]["if"],
            "needs.plan.outputs.scheduled == 'true'",
        )
        result = cli.invoke(
            rawvault.cli.app,
            [
                "list-feeds",
                "--format",
                "json",
                "--enabled-only",
                "--cadence",
                cadence,
            ],
        )
        check.assertEqual(result.exit_code, 0, result.output)
        check.assertEqual(json.loads(result.output), [])
