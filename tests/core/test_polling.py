"""Exercise conditional polling, backstop verification and ledger retention."""

import datetime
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
        self.version = ""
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


def _feed(backstop: int | None = None) -> rawvault.config.FeedConfig:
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
                rawvault.contracts.FetchTarget(
                    "resource", _URL, "csv", upstream_version=upstream.version
                ),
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
    skip_key = rawvault.ledger.event_key(skip)
    saved = rawvault.ledger.read(tmp_path / skip_key, skip_key)
    check.assertEqual(saved.observations, ())
    check.assertEqual(saved.probe_state, skip.probe_state)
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
    feed = _feed(backstop=24)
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


def test_new_revision_with_identical_bytes_resets_probe_interval(
    tmp_path: pathlib.Path, origin: _Origin
) -> None:
    """Respond to upstream revisions without claiming the content changed."""
    check = unittest.TestCase()
    feed = _feed()
    first = _run(tmp_path, feed)
    _run(tmp_path, feed)
    origin.version = "revised"
    event = _run(tmp_path, feed)
    state = rawvault.catalog.read_probe_states(tmp_path)[feed.feed_id]
    check.assertEqual(event.observations[0].status, "verified")
    check.assertEqual(state.outcome, "changed")
    check.assertEqual(state.current_probe_interval_hours, 6)
    check.assertEqual(state.last_changed_at, first.finished_at)
    check.assertEqual(len(rawvault.catalog.blobs(tmp_path)), 1)


def test_unchanged_polls_keep_only_one_set_of_observations_per_day(
    tmp_path: pathlib.Path, origin: _Origin
) -> None:
    """Record each deadline with one set of resource rows per UTC day."""
    check = unittest.TestCase()
    feed = _feed()
    _seed(tmp_path, feed)
    first = _run(tmp_path, feed)
    second = _run(tmp_path, feed)
    check.assertEqual(origin.methods, ["HEAD", "HEAD"])
    check.assertTrue((tmp_path / rawvault.ledger.event_key(first)).exists())
    key = rawvault.ledger.event_key(second)
    saved = rawvault.ledger.read(tmp_path / key, key)
    check.assertEqual(saved.observations, ())
    probe = rawvault.catalog.read_probe_states(tmp_path)[feed.feed_id]
    check.assertEqual(probe.last_checked_at, second.finished_at)
    check.assertEqual(probe.last_success_at, second.finished_at)
    check.assertEqual(probe.consecutive_unchanged_polls, 2)
    state = rawvault.catalog.freshness(tmp_path)[0]
    check.assertEqual(state["last_checked_at"], first.finished_at)
    check.assertEqual(state["last_changed_at"], _OLD_TIME)


def test_probe_backoff_resets_and_replays(
    tmp_path: pathlib.Path, origin: _Origin
) -> None:
    """Cap five quiet probes, rebuild from ledger, and reset on a correction."""
    check = unittest.TestCase()
    feed = _feed()
    vault = tmp_path / "data"
    result = _run(vault, feed)
    for count, interval in enumerate((9, 14, 21, 24, 24), 1):
        result = _run(vault, feed)
        state = rawvault.catalog.read_probe_states(vault)[feed.feed_id]
        check.assertEqual(state.consecutive_unchanged_polls, count)
        check.assertEqual(state.current_probe_interval_hours, interval)
        due = rawvault.ledger.parse_time(state.next_probe_due_at or "")
        at = rawvault.ledger.parse_time(result.finished_at)
        check.assertEqual(due - at, datetime.timedelta(hours=interval))
    before = rawvault.catalog.read_probe_states(vault)
    (tmp_path / "config").mkdir()
    (tmp_path / "config/settings.yaml").write_text("{}\n", encoding="utf-8")
    (vault / "catalog.db").unlink()
    result_cli = typer.testing.CliRunner().invoke(
        rawvault.cli.app, ["--root", str(tmp_path), "rebuild-catalog"]
    )
    check.assertEqual(result_cli.exit_code, 0, result_cli.output)
    check.assertEqual(rawvault.catalog.read_probe_states(vault), before)
    origin.etag = '"correction"'
    origin.content = b"id,value\n1,new\n"
    result = _run(vault, feed)
    state = rawvault.catalog.read_probe_states(vault)[feed.feed_id]
    check.assertEqual(state.last_changed_at, result.finished_at)
    check.assertEqual(state.consecutive_unchanged_polls, 0)
    check.assertEqual(state.current_probe_interval_hours, 6)
    check.assertEqual(state.outcome, "changed")
    check.assertEqual(len(rawvault.catalog.blobs(vault)), 2)
    methods = list(origin.methods)
    with check.assertRaises(rawvault.runner.NotDueError):
        rawvault.runner.run(
            vault,
            vault,
            rawvault.config.Settings(min_free_bytes=0),
            feed,
            rawvault.worker.Request(),
            due_only=True,
        )
    check.assertEqual(origin.methods, methods)


def test_failure_deadline_preserves_other_feed_and_retry_after(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Persist discovery failures with server cooldown and independent state."""
    check = unittest.TestCase()
    monkeypatch.delenv("VAULT_STORAGE_MODE", raising=False)
    feed = _feed()
    operator_due = datetime.datetime.now(datetime.UTC) + datetime.timedelta(
        hours=30
    )
    monkeypatch.setattr(
        rawvault.runner,
        "_worker",
        lambda *_: rawvault.worker.Outcome(
            error="Upstream HTTP 429", retry_after=operator_due.isoformat()
        ),
    )
    _run(tmp_path, feed)
    second = _run(tmp_path, feed)
    states = rawvault.catalog.read_probe_states(tmp_path)
    state = states[feed.feed_id]
    check.assertEqual(state.outcome, "probe_failure")
    check.assertEqual(state.consecutive_failures, 2)
    check.assertEqual(state.current_probe_interval_hours, 9)
    check.assertEqual(state.next_probe_due_at, operator_due.isoformat())
    check.assertIsNone(state.last_success_at)
    check.assertEqual(state.last_checked_at, second.finished_at)
    check.assertEqual(set(states), {feed.feed_id})


def test_empty_feed_matrix_is_guarded(
    tmp_path: pathlib.Path, origin: _Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Return an empty plan before the frontier, then include due feeds."""
    check = unittest.TestCase()
    cli = typer.testing.CliRunner()
    feed = _feed()
    disabled = feed.model_copy(update={"feed_id": "disabled", "enabled": False})
    held = feed.model_copy(
        update={"feed_id": "held", "license_review_required": True}
    )
    monkeypatch.setattr(
        rawvault.registry,
        "discover",
        lambda _: {item.feed_id: item for item in (feed, disabled, held)},
    )
    (tmp_path / "config").mkdir()
    (tmp_path / "config/settings.yaml").write_text("{}\n", encoding="utf-8")
    event = _run(tmp_path / "data", feed)
    filename = _ROOT / ".github/workflows/poll-feeds.yml"
    doc = yaml.safe_load(filename.read_text(encoding="utf-8"))
    step = next(
        step
        for step in doc["jobs"]["plan"]["steps"]
        if step.get("id") == "matrix"
    )
    check.assertIn("rawvault due-feeds", step["run"])
    check.assertIn("length > 0", step["run"])
    check.assertEqual(
        doc["jobs"]["ingest"]["if"], "needs.plan.outputs.scheduled == 'true'"
    )
    args = ["--root", str(tmp_path), "due-feeds", "--format", "json", "--now"]
    result = cli.invoke(rawvault.cli.app, [*args, event.finished_at])
    check.assertEqual(result.exit_code, 0, result.output)
    check.assertEqual(json.loads(result.output), [])
    result = cli.invoke(
        rawvault.cli.app, [*args, event.finished_at, "--include-disabled"]
    )
    check.assertEqual(result.exit_code, 0, result.output)
    check.assertEqual(
        [row["feed_id"] for row in json.loads(result.output)],
        ["disabled", "held"],
    )
    state = rawvault.catalog.read_probe_states(tmp_path / "data")[feed.feed_id]
    result = cli.invoke(
        rawvault.cli.app, [*args, state.next_probe_due_at or ""]
    )
    check.assertEqual(result.exit_code, 0, result.output)
    check.assertEqual(
        [row["feed_id"] for row in json.loads(result.output)], [feed.feed_id]
    )


def test_core_and_workflows_derive_feed_names_from_config() -> None:
    """Reject fixed feed IDs and obsolete workflow routes in shared code."""
    feeds = rawvault.config.load_feeds(_ROOT)
    paths = [
        *(_ROOT / "src/rawvault").glob("*.py"),
        *(_ROOT / ".github/workflows").glob("*.yml"),
    ]
    check = unittest.TestCase()
    for path in paths:
        source = path.read_text(encoding="utf-8")
        for name in (
            *feeds,
            "schedule-daily",
            "schedule-weekly",
            "schedule-monthly",
        ):
            check.assertNotIn(name, source, str(path))
