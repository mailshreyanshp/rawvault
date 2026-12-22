"""Verify dashboard rollups and its public-output field allowlist."""

import dataclasses
import datetime
import hashlib
import json
import pathlib
import sys
import unittest
import unittest.mock

import rawvault.alerts
import rawvault.catalog
import rawvault.config
import rawvault.contracts
import rawvault.dashboard
import rawvault.ledger

_NOW = datetime.datetime(2025, 5, 10, 12, tzinfo=datetime.UTC)
_LINK = "https://github.com/example-org/archive/actions/runs/42"
_ATTACK = '<script>alert("fixture-private")</script>'


def _feed(feed_id: str, *, enabled: bool = True) -> rawvault.config.FeedConfig:
    return rawvault.config.FeedConfig(
        feed_id=feed_id,
        pattern="direct_file",
        discovery_url="https://records.example/fixture.json",
        allowed_hosts=("records.example",),
        enabled=enabled,
        change_warn_hours=48,
        license="Synthetic",
    )


def _archive(
    vault: pathlib.Path,
    feed_id: str,
    day: int,
    size: int,
    *,
    expected: bool = False,
) -> None:
    at = (_NOW - datetime.timedelta(days=day)).isoformat()
    digest = hashlib.sha256(f"{feed_id}:{day}:{size}".encode()).hexdigest()
    rawvault.ledger.append(
        vault,
        rawvault.ledger.RunEvent(
            feed_id=feed_id,
            run_id=f"sample-{day}",
            started_at=at,
            finished_at=at,
            status="ok",
            workflow_run_url=_LINK,
            observations=(
                rawvault.ledger.Observation(
                    resource_id="synthetic",
                    url="https://records.example/fixture"
                    "?signature=fixture-private",
                    status="archived",
                    sha256=digest,
                    size=size,
                    tags=(rawvault.contracts.EXPECTED_SIZE_DROP_TAG,)
                    if expected
                    else (),
                ),
            ),
        ),
    )


def test_dashboard_size_history_and_privacy(tmp_path: pathlib.Path) -> None:
    """Compute deltas from distinct snapshots and omit untrusted error text."""
    check = unittest.TestCase()
    cases = {
        "growth": (100, 120),
        "shrink": (100, 70),
        "expected": (100, 30),
        "zero_base": (0, 100),
        "first_run": (None, 50),
        "missing": (None, None),
    }
    feeds = {name: _feed(name) for name in cases}
    feeds["excluded"] = _feed("excluded", enabled=False)
    feeds["quarantined"] = _feed("quarantined")
    for name, (before, after) in cases.items():
        if before is not None:
            _archive(tmp_path, name, 1, before)
        if after is not None:
            _archive(tmp_path, name, 0, after, expected=name == "expected")
    timestamp = _NOW.isoformat()
    rawvault.ledger.append(
        tmp_path,
        rawvault.ledger.RunEvent(
            feed_id="quarantined",
            run_id="quarantine",
            started_at=timestamp,
            finished_at=timestamp,
            status="failed",
            error=_ATTACK,
            workflow_run_url="javascript:fixture-private()",
            observations=(
                rawvault.ledger.Observation(
                    resource_id="synthetic",
                    url="https://records.example/private",
                    status="quarantined",
                    error=_ATTACK,
                    consecutive_failures=2,
                ),
            ),
        ),
    )
    rawvault.catalog.rebuild(tmp_path)
    output = tmp_path / "status_site"
    rawvault.dashboard.build(
        tmp_path / "catalog.db", output, feeds, 20.0, now=_NOW
    )
    raw = (output / "status.json").read_text(encoding="utf-8")
    page = (output / "index.html").read_text(encoding="utf-8")
    rows = {row["feed_id"]: row for row in json.loads(raw)["feeds"]}
    check.assertEqual(rows["growth"]["latest_bytes"], 120)
    check.assertEqual(rows["growth"]["prev_bytes"], 100)
    check.assertEqual(rows["growth"]["delta_bytes"], 20)
    check.assertEqual(rows["growth"]["delta_pct"], 20.0)
    check.assertTrue(rows["growth"]["size_anomaly"])
    check.assertEqual(rows["growth"]["latest_workflow_run"], _LINK)
    check.assertEqual(rows["growth"]["last_changed_at"], timestamp)
    check.assertEqual(
        [day["latest_bytes"] for day in rows["growth"]["history"]], [100, 120]
    )
    check.assertEqual(rows["shrink"]["delta_pct"], -30.0)
    check.assertTrue(rows["shrink"]["size_anomaly"])
    check.assertFalse(rows["expected"]["size_anomaly"])
    check.assertEqual(rows["zero_base"]["delta_bytes"], 100)
    check.assertIsNone(rows["zero_base"]["delta_pct"])
    check.assertIsNone(rows["first_run"]["prev_bytes"])
    check.assertIsNone(rows["missing"]["latest_bytes"])
    check.assertEqual(rows["missing"]["status"], "STALE")
    check.assertEqual(rows["excluded"]["status"], "EXCLUDED")
    check.assertEqual(rows["quarantined"]["status"], "QUARANTINED")
    check.assertEqual(rows["quarantined"]["consecutive_failures"], 2)
    for text in (raw, page):
        check.assertNotIn("fixture-private", text)
        check.assertNotIn("records.example", text)
        check.assertNotIn("<script", text)
    check.assertEqual(
        {path.name for path in output.iterdir()}, {"index.html", "status.json"}
    )


def test_dashboard_escapes_rendered_text() -> None:
    """Escape even a deliberately malformed summary before HTML rendering."""
    row = rawvault.dashboard._State().summary(_feed("fixture"), _NOW, 20)
    malformed = dataclasses.replace(row, feed_id=_ATTACK)
    rendered = rawvault.dashboard._html([malformed], _NOW.isoformat())
    check = unittest.TestCase()
    check.assertNotIn("<script>", rendered)
    check.assertIn("&lt;script&gt;", rendered)


def test_change_lag_stays_informational(tmp_path: pathlib.Path) -> None:
    """Render an old change separately from a healthy compact probe."""
    feed = _feed("quiet_feed")
    _archive(tmp_path, feed.feed_id, day=5, size=100)
    at = _NOW.isoformat()
    due = (_NOW + datetime.timedelta(hours=24)).isoformat()
    rawvault.ledger.append(
        tmp_path,
        rawvault.ledger.RunEvent(
            feed_id=feed.feed_id,
            run_id="quiet-check",
            started_at=at,
            finished_at=at,
            status="ok",
            probe_state=rawvault.ledger.ProbeState(
                last_checked_at=at,
                last_success_at=at,
                consecutive_unchanged_polls=4,
                current_probe_interval_hours=24,
                next_probe_due_at=due,
                outcome="unchanged",
            ),
        ),
    )
    rawvault.catalog.rebuild(tmp_path)
    output = tmp_path / "status_site"
    rawvault.dashboard.build(
        tmp_path / "catalog.db", output, {feed.feed_id: feed}, 20.0, now=_NOW
    )
    report = output / "status.json"
    row = json.loads(report.read_text(encoding="utf-8"))["feeds"][0]
    check = unittest.TestCase()
    check.assertTrue(row["change_warning"])
    check.assertEqual(row["status"], "OK")
    check.assertEqual(row["last_success_at"], at)
    check.assertEqual(row["next_probe_due_at"], due)
    with (
        unittest.mock.patch.object(
            sys, "argv", ["alerts", "digest", "--report", str(report)]
        ),
        unittest.mock.patch.object(
            rawvault.alerts, "notify", return_value="sent"
        ) as notify,
        unittest.mock.patch.object(rawvault.alerts, "ping") as heartbeat,
    ):
        check.assertEqual(rawvault.alerts.main(), 0)
    notify.assert_called_once()
    check.assertFalse(notify.call_args.kwargs["urgent"])
    check.assertIn("content change lag", notify.call_args.args[0])
    heartbeat.assert_not_called()
