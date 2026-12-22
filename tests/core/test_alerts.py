"""Verify notification routing and payloads without contacting providers."""

import io
import json
import sys
import unittest
import unittest.mock
import urllib.parse

import httpx

import rawvault.alerts

_TOPIC = "https://notify.example/test-channel"
_RUN = "https://github.com/example-org/archive/actions/runs/123"


class AlertsTest(unittest.TestCase):
    """Check safe delivery with mocked provider responses."""

    def test_ntfy_priorities_and_redaction(self) -> None:
        """Set the required headers and redact secrets before posting."""
        requests: list[httpx.Request] = []

        def respond(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(200)

        env = {
            "NTFY_TOPIC_URL": _TOPIC,
            "NTFY_TOKEN": "fixture-bearer",
            "HEALTHCHECKS_PING_URL": "https://ping.example/fixture-secret",
            "EXAMPLE_FEED_API_KEY": "fixture-feed-key",
        }
        signed = (
            "https://files.example/archive?X-Amz-Signature=fixture-signature"
        )
        with self.assertNoLogs("httpx", level="DEBUG"):
            for urgent in (True, False):
                result = rawvault.alerts.notify(
                    f"Test {signed} {_TOPIC} fixture-bearer "
                    f"{env['HEALTHCHECKS_PING_URL']} fixture-feed-key "
                    "Bearer unknown-header-token",
                    urgent=urgent,
                    run_url=_RUN,
                    env=env,
                    transport=httpx.MockTransport(respond),
                )
                self.assertEqual(result, "sent")
        self.assertEqual(
            [request.headers["Priority"] for request in requests], ["5", "2"]
        )
        self.assertEqual(requests[0].headers["Tags"], "rotating_light,warning")
        self.assertNotIn("Tags", requests[1].headers)
        for request in requests:
            self.assertEqual(request.headers["Click"], _RUN)
            self.assertEqual(
                request.headers["Authorization"], "Bearer fixture-bearer"
            )
            self.assertEqual(
                request.content,
                b"Test [redacted] [redacted] [redacted] [redacted] "
                b"[redacted] [redacted]",
            )

    def test_pushover_emergency_fallback(self) -> None:
        """Use a finite emergency retry window if ntfy refuses delivery."""
        requests: list[httpx.Request] = []

        def respond(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if request.url.host == "notify.example":
                return httpx.Response(503, text="untrusted provider response")
            return httpx.Response(200, json={"status": 1})

        result = rawvault.alerts.notify(
            "Quarantined: 1 resource",
            urgent=True,
            run_url=_RUN,
            env={
                "NTFY_TOPIC_URL": _TOPIC,
                "PUSHOVER_USER_KEY": "fixture-user",
                "PUSHOVER_APP_TOKEN": "fixture-app",
            },
            transport=httpx.MockTransport(respond),
        )
        self.assertEqual(result, "sent")
        self.assertEqual(requests[1].url.host, "api.pushover.net")
        fields = urllib.parse.parse_qs(requests[1].content.decode())
        self.assertEqual(fields["priority"], ["2"])
        self.assertEqual(fields["retry"], ["300"])
        self.assertEqual(fields["expire"], ["3600"])
        self.assertEqual(fields["url"], [_RUN])

    def test_telegram_digest_is_silent(self) -> None:
        """Fall back to Telegram for a digest and accept only safe links."""

        def respond(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.host, "api.telegram.org")
            self.assertEqual(
                json.loads(request.content),
                {
                    "chat_id": "1234",
                    "text": "Daily totals",
                    "disable_notification": True,
                },
            )
            return httpx.Response(200, json={"ok": True})

        result = rawvault.alerts.notify(
            "Daily totals",
            urgent=False,
            run_url="javascript:injection()",
            env={"TELEGRAM_BOT_TOKEN": "1:fixture", "TELEGRAM_CHAT_ID": "1234"},
            transport=httpx.MockTransport(respond),
        )
        self.assertEqual(result, "sent")

    def test_disabled_delivery_and_cli_dry_run(self) -> None:
        """A dry test preview never sends an HTTP notification."""
        output = io.StringIO()
        with (
            unittest.mock.patch.object(rawvault.alerts, "_post") as post,
            unittest.mock.patch.object(
                sys, "argv", ["alerts", "test", "--dry-run"]
            ),
            unittest.mock.patch.object(sys, "stdout", output),
        ):
            self.assertEqual(
                rawvault.alerts.notify("test", urgent=True, env={}), "disabled"
            )
            self.assertEqual(rawvault.alerts.main(), 0)
            post.assert_not_called()
        self.assertEqual(json.loads(output.getvalue())["priority"], 5)

    def test_failure_ping_redacts_diagnostic(self) -> None:
        """Retain Healthchecks phase URLs and sanitize the failure body."""
        ping_url = "https://hc-ping.com/fixture-check"
        with (
            unittest.mock.patch.dict(
                "os.environ", {"HEALTHCHECKS_PING_URL": ping_url}, clear=True
            ),
            unittest.mock.patch.object(
                rawvault.alerts, "_post", return_value=True
            ) as post,
        ):
            self.assertTrue(rawvault.alerts.ping("fixture", "start"))
            self.assertTrue(rawvault.alerts.ping("fixture", "success"))
            self.assertTrue(
                rawvault.alerts.ping("fixture", "fail", f"Failed {ping_url}")
            )
            self.assertEqual(
                post.call_args_list,
                [
                    unittest.mock.call(f"{ping_url}/start", content=None),
                    unittest.mock.call(ping_url, content=None),
                    unittest.mock.call(
                        f"{ping_url}/fail", content=b"Failed [redacted]"
                    ),
                ],
            )

    def test_endpoint_alert_ignores_known_and_repeated_failures(self) -> None:
        """Page for newly failing endpoints and avoid copying their errors."""
        rows: list[dict[str, object]] = [
            {"feed_id": feed, "profile": "fixture", "error": "upstream secret"}
            for feed in ("excluded_feed", "still_broken", "newly_broken")
        ]
        rows[0]["enabled"] = False
        self.assertEqual(
            rawvault.alerts.endpoint_message(rows, rows[1:2], set()),
            "Newly broken endpoints: newly_broken (fixture)",
        )
        self.assertIsNone(
            rawvault.alerts.endpoint_message(rows[:2], rows[1:2], set())
        )
