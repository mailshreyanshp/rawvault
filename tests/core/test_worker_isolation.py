"""Exercise subprocess environment and worker failure containment."""

import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

import filelock

import rawvault.config
import rawvault.runner
import rawvault.worker


def _feed(worker_timeout: float | None = None) -> rawvault.config.FeedConfig:
    return rawvault.config.FeedConfig(
        feed_id="synthetic_fixture",
        pattern="direct_file",
        discovery_url="https://example.org/feed.csv",
        allowed_hosts=("example.org",),
        optional_env_vars=("CURRENT_FEED_KEY",),
        worker_timeout=worker_timeout,
        license="Synthetic",
    )


class WorkerIsolationTest(unittest.TestCase):
    """Verify least privilege and controller fault isolation."""

    def test_child_environment(self) -> None:
        """Observe which values a child inherits from the allowlist."""
        original = {
            "VAULT_CLOUD_SECRET_ACCESS_KEY": "fake",
            "CLOUDFLARE_API_TOKEN": "fake",
            "HEALTHCHECKS_PING_URL": "fake",
            "NTFY_TOPIC_URL": "fake",
            "NTFY_TOKEN": "fake",
            "PUSHOVER_USER_KEY": "fake",
            "PUSHOVER_APP_TOKEN": "fake",
            "TELEGRAM_BOT_TOKEN": "fake",
            "TELEGRAM_CHAT_ID": "fake",
            "GITHUB_TOKEN": "fake",
            "SIBLING_FEED_KEY": "fake",
            "CURRENT_FEED_KEY": "synthetic",
            "PYTHONPATH": "fake",
        }
        command = "import json,os;print(json.dumps(dict(os.environ)))"
        with tempfile.TemporaryDirectory() as directory:
            stage = pathlib.Path(directory)
            feed = _feed().model_copy(
                update={
                    "optional_env_vars": tuple(
                        key for key in original if key != "SIBLING_FEED_KEY"
                    ),
                }
            )
            env = rawvault.runner.worker_environment(original, feed, stage)
            result = subprocess.run(
                [sys.executable, "-I", "-c", command],
                env=env,
                check=True,
                text=True,
                capture_output=True,
                timeout=20,
            )
            environment = json.loads(result.stdout)
            self.assertEqual(environment["CURRENT_FEED_KEY"], "synthetic")
            self.assertEqual(
                environment["RAWVAULT_STAGING_DIR"], env["RAWVAULT_STAGING_DIR"]
            )
            for key in original.keys() - {"CURRENT_FEED_KEY"}:
                self.assertNotIn(key, environment)

    def test_timeout_and_crash_are_bounded(self) -> None:
        """Return sanitized results for timeouts and subprocess crashes."""
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            settings = rawvault.config.Settings(worker_timeout=0.00001)
            outcome = rawvault.runner._worker(
                root, settings, _feed(), root, rawvault.worker.Request()
            )
            self.assertEqual(outcome.error, "worker exceeded wall-clock limit")
            with unittest.mock.patch.object(
                subprocess,
                "run",
                return_value=subprocess.CompletedProcess([], 77),
            ):
                crash = rawvault.runner._worker(
                    root, settings, _feed(), root, rawvault.worker.Request()
                )
            self.assertEqual(crash.error, "worker exited 77")
            self.assertEqual(crash.observations, ())

    def test_feed_timeout_applies_only_to_ingestion(self) -> None:
        """Pass the feed override for ingest and the default for audit."""
        settings = rawvault.config.Settings(worker_timeout=45.0)
        feed = _feed(worker_timeout=3600.0)
        with (
            tempfile.TemporaryDirectory() as directory,
            unittest.mock.patch.object(
                subprocess,
                "run",
                return_value=subprocess.CompletedProcess([], 77),
            ) as process,
        ):
            root = pathlib.Path(directory)
            for audit, expected in ((False, 3600.0), (True, 45.0)):
                with self.subTest(audit=audit):
                    rawvault.runner._worker(
                        root,
                        settings,
                        feed,
                        root,
                        rawvault.worker.Request(audit=audit),
                    )
                    self.assertEqual(
                        process.call_args.kwargs["timeout"], expected
                    )

    def test_per_feed_lock_fails_closed(self) -> None:
        """Reject a concurrent run without creating source observations."""
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            feed = _feed()
            with filelock.FileLock(root / f".{feed.feed_id}.lock"):
                with self.assertRaises(filelock.Timeout):
                    rawvault.runner.run(
                        root,
                        root,
                        rawvault.config.Settings(min_free_bytes=0),
                        feed,
                        rawvault.worker.Request(),
                    )
            self.assertFalse((root / "ledger").exists())
