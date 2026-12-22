"""Exercise crawler boundaries without public network calls."""

import unittest
from collections.abc import Callable

import httpx

import rawvault.config
import rawvault.net


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.delays: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.delays.append(seconds)
        self.now += seconds


class NetworkTest(unittest.TestCase):
    """Verify host scopes, retry behavior, and sensitive diagnostics."""

    def setUp(self) -> None:
        """Build a fake clock and explicit feed policy."""
        self.clock = _Clock()
        self.settings = rawvault.config.Settings()
        self.feed = rawvault.config.FeedConfig(
            feed_id="synthetic",
            pattern="direct_file",
            discovery_url="https://records.example/index",
            allowed_hosts=("records.example", "download.example"),
            api_authorized="Synthetic API fixture",
            license="Synthetic fixture",
        )

    def _client(
        self,
        respond: Callable[[httpx.Request], httpx.Response],
        ips: tuple[str, ...] = ("93.184.215.14",),
    ) -> rawvault.net.ScopedHttpClient:
        return rawvault.net.ScopedHttpClient(
            self.settings,
            self.feed,
            transport=httpx.MockTransport(respond),
            resolve=lambda _: ips,
            monotonic=self.clock,
            sleep=self.clock.sleep,
        )

    def test_dns_rejection_happens_before_transport(self) -> None:
        """Reject mixed IPv4, metadata, and scoped IPv6 DNS responses."""

        def respond(_: httpx.Request) -> httpx.Response:
            self.fail("Transport called for a prohibited address")

        for address in (
            "127.0.0.1",
            "169.254.169.254",
            "224.0.0.1",
            "fd00::1",
            "::ffff:192.168.1.2",
            "fe80::1%2",
        ):
            with (
                self.subTest(address=address),
                self._client(respond, ("93.184.215.14", address)) as client,
                self.assertRaisesRegex(rawvault.net.NetworkError, "address"),
            ):
                client.get_json("https://records.example/index")

    def test_redirect_revalidates_host_and_drops_headers(self) -> None:
        """Drop source credentials before an approved cross-host redirect."""
        seen: list[httpx.Request] = []

        def respond(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            if request.url.host == "records.example":
                return httpx.Response(
                    302, headers={"Location": "https://download.example/data"}
                )
            return httpx.Response(200, content=b"[]")

        with self._client(respond) as client:
            value = client.get_json(
                "https://records.example/index",
                headers={"Authorization": "fixture", "X-API-Key": "fixture"},
            )
            self.assertEqual(value, [])
            self.assertEqual(
                client.hops, ("records.example", "download.example")
            )
        self.assertIn("Authorization", seen[0].headers)
        self.assertNotIn("Authorization", seen[1].headers)
        self.assertNotIn("X-API-Key", seen[1].headers)

    def test_redirect_outside_allowlist_is_blocked(self) -> None:
        """Record the announced host without connecting to it."""
        seen: list[str] = []

        def respond(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.host)
            return httpx.Response(
                302, headers={"Location": "https://evil.test"}
            )

        with self._client(respond) as client:
            with self.assertRaisesRegex(rawvault.net.NetworkError, "allowlist"):
                client.get_json("https://records.example/index")
            self.assertEqual(client.last_status, 302)
            self.assertEqual(client.hops, ("records.example", "evil.test"))
        self.assertEqual(seen, ["records.example"])

    def test_robots_specific_rules_and_cache(self) -> None:
        """Apply wildcard and exact-path rules before any HTML request."""
        paths: list[str] = []

        def respond(request: httpx.Request) -> httpx.Response:
            paths.append(request.url.path)
            if request.url.path == "/robots.txt":
                return httpx.Response(
                    200,
                    text=(
                        "User-agent: *\nDisallow: /\n"
                        "User-agent: rawvault\nDisallow: /indexes/*\n"
                        "Allow: /indexes/open$\n"
                    ),
                )
            return httpx.Response(200, text="<html>public</html>")

        with self._client(respond) as client:
            for target in ("/indexes/closed", "/indexes/open/child"):
                with self.assertRaisesRegex(
                    rawvault.net.NetworkError, "robots.txt disallows"
                ):
                    client.get_text(f"https://records.example{target}")
            self.assertIn(
                "public",
                client.get_text("https://records.example/indexes/open"),
            )
        self.assertEqual(paths, ["/robots.txt", "/indexes/open"])

    def test_unavailable_robots_exception_is_scoped(self) -> None:
        """Use the same crawler identity and keep index denials in force."""
        seen: list[tuple[str, str]] = []
        self.feed = self.feed.model_copy(
            update={"allow_unavailable_robots": True}
        )

        def respond(request: httpx.Request) -> httpx.Response:
            seen.append((request.url.path, request.headers["user-agent"]))
            return httpx.Response(403)

        with (
            self._client(respond) as client,
            self.assertRaisesRegex(rawvault.net.NetworkError, "HTTP 403"),
        ):
            client.get_text(self.feed.discovery_url)
        ua = self.settings.user_agent
        self.assertEqual(seen, [("/robots.txt", ua), ("/index", ua)])

    def test_robots_exception_preserves_real_rules_and_backoff(self) -> None:
        """Keep explicit disallows, throttles, and outages closed."""
        self.feed = self.feed.model_copy(
            update={"allow_unavailable_robots": True}
        )
        for status in (200, 429, 503):

            def respond(request: httpx.Request) -> httpx.Response:
                self.assertEqual(request.url.path, "/robots.txt")
                return httpx.Response(status, text="User-agent: *\nDisallow: /")

            with (
                self.subTest(status=status),
                self._client(respond) as client,
                self.assertRaisesRegex(rawvault.net.NetworkError, "robots.txt"),
            ):
                client.get_text(self.feed.discovery_url)

    def test_key_rejection_uses_public_pace_for_rest_of_worker(self) -> None:
        """Remove a rejected key once and apply the public request interval."""
        self.feed = self.feed.model_copy(
            update={"allow_keyless_fallback": True, "rate_per_second": 1 / 14}
        )
        seen: list[tuple[float, bool]] = []

        def respond(request: httpx.Request) -> httpx.Response:
            has_key = "x-api-key" in request.headers
            seen.append((self.clock(), has_key))
            if has_key:
                return httpx.Response(403, json={"code": "API_KEY_DISABLED"})
            return httpx.Response(200, json={"code": 0})

        with self._client(respond) as client:
            for _ in range(2):
                result = client.get_json(
                    self.feed.discovery_url, headers={"X-API-Key": "fixture"}
                )
                self.assertEqual(result, {"code": 0})
        self.assertEqual(seen, [(0.0, True), (14.0, False), (28.0, False)])

    def test_keyless_fallback_does_not_retry_access_blocks(self) -> None:
        """Restrict anonymous retries to credential-specific API errors."""
        self.feed = self.feed.model_copy(
            update={"allow_keyless_fallback": True}
        )
        self.settings = self.settings.model_copy(update={"max_attempts": 1})
        for status in (403, 429):

            def respond(request: httpx.Request) -> httpx.Response:
                self.assertIn("x-api-key", request.headers)
                return httpx.Response(status, text="<html>Access denied</html>")

            with (
                self.subTest(status=status),
                self._client(respond) as client,
                self.assertRaisesRegex(rawvault.net.NetworkError, str(status)),
            ):
                client.get_json(
                    self.feed.discovery_url, headers={"X-API-Key": "fixture"}
                )

    def test_adaptive_retry_and_conditional_headers(self) -> None:
        """Combine server delay with jitter and retain HTTP validators."""
        attempts: list[tuple[float, httpx.Request]] = []

        def respond(request: httpx.Request) -> httpx.Response:
            attempts.append((self.clock(), request))
            if len(attempts) == 1:
                return httpx.Response(429, headers={"Retry-After": "3"})
            if len(attempts) == 2:
                return httpx.Response(503)
            return httpx.Response(304)

        with self._client(respond) as client:
            with client.open(
                "https://records.example/index",
                conditional=rawvault.net.ConditionalRequest(
                    '"etag"',
                    "Thu, 01 Jan 2026 00:00:00 GMT",
                    rawvault.net.validator_scope(
                        "https://records.example/index"
                    ),
                ),
            ) as response:
                self.assertEqual(response.status_code, 304)
        self.assertGreaterEqual(attempts[1][0] - attempts[0][0], 3)
        self.assertGreaterEqual(attempts[2][0] - attempts[1][0], 3.999999)
        for _, request in attempts:
            self.assertEqual(request.headers["If-None-Match"], '"etag"')
            self.assertEqual(
                request.headers["If-Modified-Since"],
                "Thu, 01 Jan 2026 00:00:00 GMT",
            )

    def test_redirect_validators_follow_the_previous_representation(
        self,
    ) -> None:
        """Avoid applying validators to a new path on the publisher host."""
        next_path = "/stable.csv"
        sent: list[tuple[str, str | None]] = []

        def respond(request: httpx.Request) -> httpx.Response:
            sent.append(
                (request.url.path, request.headers.get("If-None-Match"))
            )
            if request.url.path == "/latest":
                return httpx.Response(302, headers={"Location": next_path})
            return httpx.Response(304)

        condition = rawvault.net.ConditionalRequest(
            etag='"same-tag"',
            scope=rawvault.net.validator_scope(
                "https://records.example/stable.csv"
            ),
        )
        url = "https://records.example/latest"
        with self._client(respond) as client:
            with client.open(url, conditional=condition) as response:
                self.assertEqual(response.status_code, 304)
            self.assertEqual(
                sent, [("/latest", None), ("/stable.csv", '"same-tag"')]
            )
            sent.clear()
            next_path = "/release.csv"
            with self.assertRaisesRegex(rawvault.net.NetworkError, "matching"):
                with client.open(url, conditional=condition):
                    self.fail("Unsolicited HTTP 304 was accepted")
            self.assertEqual(sent, [("/latest", None), ("/release.csv", None)])

    def test_retry_after_applies_to_other_resources_on_that_host(self) -> None:
        """Retain a publisher cooldown after returning the first failure."""
        sent: list[str] = []

        def respond(request: httpx.Request) -> httpx.Response:
            sent.append(request.url.path)
            if request.url.path == "/limited":
                return httpx.Response(429, headers={"Retry-After": "600"})
            return httpx.Response(200, content=b"[]")

        with self._client(respond) as client:
            with self.assertRaises(rawvault.net.NetworkError) as first:
                client.get_json("https://records.example/limited")
            self.assertEqual(first.exception.retry_after, 600)
            with self.assertRaises(rawvault.net.NetworkError) as second:
                client.get_json("https://records.example/next")
            self.assertEqual(second.exception.retry_after, 600)
            self.assertEqual(second.exception.status, 429)
            self.assertEqual(sent, ["/limited"])
            self.assertEqual(
                client.get_json("https://download.example/other-host"), []
            )
            self.clock.sleep(601)
            self.assertEqual(
                client.get_json("https://records.example/next"), []
            )
            self.assertEqual(sent, ["/limited", "/other-host", "/next"])

    def test_robots_checks_the_normalized_path(self) -> None:
        """Evaluate robots rules against the same path used for the request."""
        paths: list[str] = []

        def respond(request: httpx.Request) -> httpx.Response:
            paths.append(request.url.path)
            return httpx.Response(
                200, text="User-agent: rawvault\nDisallow: /private\n"
            )

        with self._client(respond) as client:
            with self.assertRaisesRegex(rawvault.net.NetworkError, "disallows"):
                client.get_text("https://records.example/index/../private")
        self.assertEqual(paths, ["/robots.txt"])

    def test_signed_url_canonicalization_and_error_redaction(self) -> None:
        """Keep identity parameters while omitting signed credentials."""
        url = (
            "https://records.example/a?version=2&X-Amz-Signature=fixture"
            "&token=fixture&sig=fixture#fragment"
        )
        self.assertEqual(
            rawvault.net.canonical_url(url),
            "https://records.example/a?version=2",
        )
        self.assertEqual(
            rawvault.net.redact_url(url), "https://records.example/a"
        )

        def respond(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError(str(request.url), request=request)

        with self._client(respond) as client:
            with self.assertRaises(rawvault.net.NetworkError) as failure:
                client.get_json(url)
        self.assertNotIn("fixture", str(failure.exception))
