"""Exercise archive integrity, crash recovery, and conditional cloud writes."""

import concurrent.futures
import contextlib
import io
import os
import pathlib
import sqlite3
import stat
import tempfile
import unittest
import unittest.mock

import botocore.response
import mypy_boto3_s3

import rawvault.alerts as alerts
import rawvault.catalog as catalog
import rawvault.config as config
import rawvault.contracts as contracts
import rawvault.ledger as ledger
import rawvault.runner as runner
import rawvault.storage.base as base
import rawvault.storage.local as local
import rawvault.storage.replication as replication
import rawvault.storage.s3_compat as s3_compat
import rawvault.worker as worker

_START = "2026-12-01T00:00:00+00:00"
_FINISH = "2026-12-01T00:00:10+00:00"


class PersistenceTest(unittest.TestCase):
    """Exercise filesystem publication and ledger replay."""

    def setUp(self) -> None:
        """Set aside a fresh isolated vault and synthetic staged content."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = pathlib.Path(directory.name)
        self.payload = b"id,value\n1,7\n"
        self.source = self.root / "staged.csv"
        self.source.write_bytes(self.payload)
        self.sha256, self.size = base.hash_file(self.source)

    def _archive(self) -> ledger.Observation:
        return ledger.Observation(
            resource_id="fixture",
            url="https://example.org/synthetic.csv",
            status="archived",
            sha256=self.sha256,
            size=self.size,
            etag='"v1"',
        )

    def _event(self, run_id: str = "run-1") -> ledger.RunEvent:
        return ledger.RunEvent(
            feed_id="synthetic",
            run_id=run_id,
            started_at=_START,
            finished_at=_FINISH,
            status="ok",
            observations=(self._archive(),),
        )

    def test_publication_crash_retains_staged_bytes(self) -> None:
        """Simulate the process failing at the atomic rename."""
        store = local.LocalCASBackend(self.root)
        args = (self.source, self.sha256, self.size)
        with unittest.mock.patch.object(
            os, "replace", side_effect=OSError("injected rename failure")
        ):
            with self.assertRaises(OSError):
                store.put_file(*args)
        expected = self.root / base.blob_key(self.sha256)
        self.assertFalse(expected.exists())
        self.assertEqual(self.source.read_bytes(), self.payload)
        store.put_file(*args)
        self.assertEqual(expected.read_bytes(), self.payload)

    def test_dedup_and_single_byte_corruption(self) -> None:
        """Deduplicate verified objects and flag equal-size bit rot."""
        store = local.LocalCASBackend(self.root)
        args = (self.source, self.sha256, self.size)
        key = store.put_file(*args)
        final = self.root / key
        initial = final.stat().st_mtime_ns
        self.assertEqual(store.put_file(*args), key)
        self.assertEqual(final.stat().st_mtime_ns, initial)
        final.chmod(stat.S_IREAD | stat.S_IWRITE)
        final.write_bytes(self.payload[:-1] + b"X")
        self.assertFalse(
            store.verify(key, self.sha256, self.size, full_hash=True)
        )
        with self.assertRaises(base.IntegrityError):
            store.put_file(*args)

    def test_parallel_writers_and_event_integrity(self) -> None:
        """Preserve independent parallel events and reject event mutation."""
        events = [self._event(f"run-{index}") for index in range(12)]
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
            paths = list(executor.map(self._append, events))
        self.assertEqual(len(set(paths)), len(events))
        checkpoint = paths[0]
        event = events[0]
        self.assertEqual(
            ledger.read(checkpoint, ledger.event_key(event)), event
        )
        self.assertEqual(self._append(event), checkpoint)
        checkpoint.chmod(stat.S_IREAD | stat.S_IWRITE)
        raw = checkpoint.read_bytes().replace(
            b'"status":"ok"', b'"status":"no"'
        )
        checkpoint.write_bytes(raw)
        with self.assertRaises(base.IntegrityError):
            ledger.read(checkpoint, ledger.event_key(event))

    def _append(self, event: ledger.RunEvent) -> pathlib.Path:
        return ledger.append(self.root, event)

    def test_replay_after_catalog_removal(self) -> None:
        """Recreate SQLite and projections, keeping the archived 304 base."""
        scope = "a" * 64
        event = self._event().model_copy(
            update={
                "observations": (
                    self._archive().model_copy(
                        update={"validator_scope": scope}
                    ),
                ),
            }
        )
        self._append(event)
        event = ledger.RunEvent(
            feed_id="synthetic",
            run_id="run-2",
            started_at=_FINISH,
            finished_at=_FINISH,
            status="ok",
            observations=(
                ledger.Observation(
                    resource_id="fixture",
                    url="https://example.org/synthetic.csv",
                    status="unchanged",
                ),
            ),
        )
        self._append(event)
        before = catalog.rebuild(self.root)
        projection = self.root / "index" / "catalog_index.json"
        saved = projection.read_bytes()
        (self.root / "catalog.db").unlink()
        self.assertEqual(catalog.rebuild(self.root), before)
        self.assertEqual(projection.read_bytes(), saved)
        self.assertEqual(before["observations"], 2)
        self.assertEqual(before["frontier"], 1)
        self.assertEqual(catalog.blobs(self.root), ((self.sha256, self.size),))
        state = catalog.read_state(self.root, "synthetic")["fixture"]
        self.assertEqual(state.last_sha256, self.sha256)
        self.assertEqual(state.last_etag, '"v1"')
        self.assertEqual(state.last_validator_scope, scope)

    def test_failed_transaction_preserves_wal_snapshot(self) -> None:
        """Roll back a failed rebuild and leave committed state readable."""
        self._append(self._event())
        original = catalog.rebuild(self.root)
        self._append(self._event("run-2"))
        with unittest.mock.patch.object(
            catalog,
            "_store_state",
            side_effect=OSError("injected interruption"),
        ):
            with self.assertRaises(OSError):
                catalog.rebuild(self.root)
        with contextlib.closing(
            sqlite3.connect(self.root / "catalog.db")
        ) as conn:
            self.assertEqual(
                conn.execute("PRAGMA journal_mode").fetchone(), ("wal",)
            )
            self.assertEqual(
                conn.execute("SELECT count(*) FROM runs").fetchone(), (1,)
            )
        self.assertEqual(
            catalog.rebuild(self.root)["runs"], original["runs"] + 1
        )

    def test_expected_size_drop_preserves_size_and_baseline(self) -> None:
        """Replay a compact accepted sentinel and verify its own 304 size."""
        self._append(self._event())
        small = self.root / "sentinel"
        small.write_bytes(b"a")
        digest, size = base.hash_file(small)
        item = ledger.Observation(
            resource_id="fixture",
            url="https://example.org/synthetic.csv",
            status="archived",
            sha256=digest,
            size=size,
            tags=(contracts.EXPECTED_SIZE_DROP_TAG,),
        )
        event = self._event("run-2").model_copy(
            update={"observations": (item,)}
        )
        self._append(event)
        catalog.rebuild(self.root)
        state = catalog.read_state(self.root, "synthetic")["fixture"]
        self.assertEqual(state.median_bytes, self.size)
        self.assertEqual(state.last_size, size)
        self.assertIsNone(state.last_etag)
        target = contracts.FetchTarget(item.resource_id, item.url, "csv")
        unchanged = worker._unchanged(target, state, "conditional")
        self.assertEqual((unchanged.sha256, unchanged.size), (digest, size))

    def test_mirror_receipt_follows_verified_copy(self) -> None:
        """Create a receipt only after verifying the mirror's object bytes."""
        primary = local.LocalCASBackend(self.root)
        mirror = local.LocalCASBackend(self.root / "mirror")
        key = primary.put_file(self.source, self.sha256, self.size)
        self.assertTrue(
            replication.replicate(
                primary, mirror, self.root, self.sha256, self.size
            )
        )
        self.assertTrue(
            mirror.verify(key, self.sha256, self.size, full_hash=True)
        )
        receipt = self.root / "state" / "replicated" / f"{self.sha256}.json"
        self.assertTrue(receipt.is_file())

    def test_cloud_history_refuses_unpublished_events(self) -> None:
        """Require an explicit push before using a local vault in cloud mode."""
        self._append(self._event())
        remote = unittest.mock.Mock(spec=s3_compat.S3CompatBackend)
        remote.ledger_keys.return_value = ()
        with self.assertRaisesRegex(
            s3_compat.CloudError, "rawvault sync-cloud"
        ):
            s3_compat.fetch_ledger(remote, self.root)

    def test_cloud_publication_failure_does_not_publish_local_event(
        self,
    ) -> None:
        """Keep rejected cloud events out of replay and ping failure."""
        feed = config.FeedConfig(
            feed_id="synthetic",
            pattern="direct_file",
            discovery_url="https://example.org/synthetic.csv",
            allowed_hosts=("example.org",),
            license="Synthetic fixture",
        )
        remote = unittest.mock.Mock(spec=s3_compat.S3CompatBackend)
        remote.ledger_keys.return_value = ()
        remote.verify.return_value = True

        def process(
            root: pathlib.Path,
            settings: config.Settings,
            feed_config: config.FeedConfig,
            staging: pathlib.Path,
            request: worker.Request,
        ) -> worker.Outcome:
            self.assertEqual(request.state, ())
            (staging / "0.part").write_bytes(self.payload)
            return worker.Outcome(observations=(self._archive(),))

        with (
            unittest.mock.patch.object(
                runner, "cloud_backend", return_value=remote
            ),
            unittest.mock.patch.object(runner, "_worker", side_effect=process),
            unittest.mock.patch.object(
                alerts, "ping", return_value=True
            ) as ping,
            unittest.mock.patch.object(
                s3_compat,
                "upload_ledger",
                side_effect=s3_compat.CloudError("test"),
            ),
        ):
            with self.assertRaises(s3_compat.CloudError):
                runner.run(
                    self.root,
                    self.root,
                    config.Settings(min_free_bytes=0),
                    feed,
                    worker.Request(),
                )
        self.assertEqual(catalog.rebuild(self.root)["runs"], 0)
        self.assertEqual(
            ping.call_args_list,
            [
                unittest.mock.call("synthetic", "start"),
                unittest.mock.call(
                    "synthetic", "fail", "Controller error: CloudError"
                ),
            ],
        )


class CloudPublicationTest(unittest.TestCase):
    """Verify write preconditions and local mirror command construction."""

    def setUp(self) -> None:
        """Prepare a mocked client and an on-disk synthetic object."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = pathlib.Path(directory.name) / "test"
        self.data = b"synthetic bytes"
        self.path.write_bytes(self.data)
        self.checksum, self.size = base.hash_file(self.path)
        self.client = unittest.mock.Mock(spec=mypy_boto3_s3.S3Client)
        self.backend = s3_compat.S3CompatBackend(self.client, "test-bucket")
        self.client.head_object.return_value = {"ContentLength": self.size}
        stream = botocore.response.StreamingBody(
            io.BytesIO(self.data), self.size
        )
        self.client.get_object.return_value = {"Body": stream}

    def test_s3_put_only(self) -> None:
        """Send IfNoneMatch and perform no mutable or destructive actions."""
        key = self.backend.put_file(self.path, self.checksum, self.size)
        request = self.client.put_object.call_args.kwargs
        self.assertEqual(request["IfNoneMatch"], "*")
        self.assertEqual(request["Key"], key)
        self.assertEqual(request["Metadata"], {"sha256": self.checksum})
        operations = [call[0] for call in self.client.mock_calls]
        self.assertEqual(
            operations, ["put_object", "head_object", "get_object"]
        )

    def test_multipart_completion_is_conditional(self) -> None:
        """Apply atomic write-once at completion, including after each part."""
        import botocore.exceptions

        missing = botocore.exceptions.ClientError(
            {
                "ResponseMetadata": {
                    "HTTPStatusCode": 404,
                    "HTTPHeaders": {},
                    "HostId": "",
                    "RequestId": "test",
                    "RetryAttempts": 0,
                },
                "Error": {"Code": "404"},
            },
            "HeadObject",
        )
        self.client.head_object.side_effect = [
            missing,
            {"ContentLength": self.size},
        ]
        self.client.create_multipart_upload.return_value = {"UploadId": "test"}
        self.client.upload_part.return_value = {"ETag": '"part"'}
        with unittest.mock.patch.object(s3_compat, "_SINGLE_PUT_LIMIT", 4):
            with unittest.mock.patch.object(s3_compat, "_PART_SIZE", 4):
                self.backend.put_file(self.path, self.checksum, self.size)
        self.assertEqual(self.client.upload_part.call_count, 4)
        complete = self.client.complete_multipart_upload.call_args.kwargs
        self.assertEqual(complete["IfNoneMatch"], "*")
        self.client.put_object.assert_not_called()

    def test_rclone_copy_only(self) -> None:
        """Supply copy, immutable mode, and a literal separator."""
        copy = s3_compat.build_rclone_copy_command(
            "vault:bucket", str(self.path)
        )
        self.assertEqual(copy[:2], ["rclone", "copy"])
        self.assertIn("--immutable", copy)
        self.assertEqual(copy[-3:], ["--", "vault:bucket", str(self.path)])
