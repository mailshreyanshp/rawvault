"""Fetch allowlisted public HTTPS resources with crawler politeness."""

import contextlib
import dataclasses
import datetime
import email.utils
import hashlib
import ipaddress
import json
import math
import random
import re
import socket
import time
import urllib.parse
from collections.abc import Callable, Iterator, Mapping, Sequence

import httpx

import rawvault.config

_REDIRECTS = frozenset({301, 302, 303, 307, 308})
_SIGNED_KEYS = frozenset(
    {
        "access_token",
        "api_key",
        "apikey",
        "auth",
        "authorization",
        "awsaccesskeyid",
        "credential",
        "download_token",
        "expires",
        "googleaccessid",
        "hmac",
        "key-pair-id",
        "jwt",
        "policy",
        "refresh_token",
        "sas",
        "se",
        "sig",
        "signature",
        "sip",
        "skoid",
        "sks",
        "skt",
        "sktid",
        "ske",
        "skv",
        "sp",
        "spr",
        "sr",
        "srt",
        "ss",
        "st",
        "sv",
        "token",
        "x-api-key",
    }
)
_SIGNED_PREFIXES = ("x-amz-", "x-goog-", "x-ms-")
_CONTROLLED_HEADERS = frozenset(
    {
        "host",
        "user-agent",
        "cookie",
        "proxy-authorization",
        "accept-encoding",
        "if-none-match",
        "if-modified-since",
    }
)
_VALIDATORS = ("If-None-Match", "If-Modified-Since")
_KEY_REJECTION = re.compile(
    r"\b(?:api[ _-]*key[ _-]+(?:is[ _-]+)?"
    r"(?:invalid|expired|disabled|revoked|unauthorized)|"
    r"(?:invalid|expired|disabled|revoked|unauthorized)[ _-]+api[ _-]*key)\b",
    re.IGNORECASE,
)
_HTML_TAG = re.compile(
    rb"<!doctype\s+html|<html[\s>]|<head[\s>]|<body[\s>]",
    re.IGNORECASE,
)
_DENIED_TITLE = re.compile(
    rb"<title[^>]*>\s*(?:404\b|403\b|access denied|page not found"
    rb"|not found|just a moment|attention required|sign in|log\s*in)",
    re.IGNORECASE,
)
_CONTROL = re.compile(r"[\x00-\x20\x7f\\]")
_PERCENT_OCTET = re.compile(r"%([0-9a-f]{2})", re.IGNORECASE)
_UNRESERVED = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
)


class NetworkError(ValueError):
    """Expose only a sanitized reason, status, and retry delay in seconds."""

    def __init__(
        self,
        reason: str,
        *,
        status: int | None = None,
        retry_after: float | None = None,
        transient: bool = False,
    ) -> None:
        """Initialize an error with caller-safe diagnostics."""
        super().__init__(reason)
        self.status = status
        self.retry_after = retry_after
        self.transient = transient


class _ApiKeyRejectedError(NetworkError):
    """Identify a structured API credential rejection."""


@dataclasses.dataclass(frozen=True, slots=True)
class ConditionalRequest:
    """Provider validators for the previously committed resource."""

    etag: str | None = None
    last_modified: str | None = None
    scope: str | None = None


@dataclasses.dataclass(slots=True)
class _HostPace:
    """Track a burst-one token bucket and recent latency and failures."""

    available_at: float = 0.0
    latency: float = 0.0
    failures: int = 0
    retry_at: float = 0.0
    retry_status: int | None = None


def join_url(base: str, url: str) -> str:
    """Resolve a link or redirect against its original URL."""
    return urllib.parse.urljoin(base, url)


def _split(url: str) -> urllib.parse.SplitResult:
    if _CONTROL.search(url):
        raise NetworkError("URL contains a prohibited character")
    try:
        parsed = urllib.parse.urlsplit(url)
        if parsed.port not in {None, 443}:
            raise NetworkError("Only the standard HTTPS port is permitted")
    except ValueError:
        raise NetworkError("Invalid URL or HTTPS port") from None
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise NetworkError("A credential-free HTTPS URL is required")
    return parsed


def _hostname(parsed: urllib.parse.SplitResult) -> str:
    host = parsed.hostname
    if host is None:
        raise NetworkError("URL host is missing")
    try:
        return host.rstrip(".").encode("idna").decode("ascii")
    except UnicodeError:
        raise NetworkError("URL host is invalid") from None


def _normalized_http_url(url: str) -> httpx.URL:
    _split(url)
    try:
        return httpx.URL(url)
    except (httpx.InvalidURL, UnicodeError):
        raise NetworkError("Invalid HTTPS URL") from None


def canonical_url(url: str) -> str:
    """Build a reproducible key with signed parameters and fragments removed."""
    parsed = _split(url)
    host = _hostname(parsed)
    query = [
        (key, value)
        for key, value in urllib.parse.parse_qsl(
            parsed.query, keep_blank_values=True
        )
        if key.lower() not in _SIGNED_KEYS
        and not key.lower().startswith(_SIGNED_PREFIXES)
    ]
    return urllib.parse.urlunsplit(
        (
            "https",
            f"[{host}]" if ":" in host else host,
            parsed.path or "/",
            urllib.parse.urlencode(query),
            "",
        )
    )


def redact_url(url: str) -> str:
    """Remove credentials, query values, and fragments from diagnostics."""
    try:
        parsed = _split(url)
        host = _hostname(parsed)
    except NetworkError:
        return "[redacted-url]"
    return urllib.parse.urlunsplit(
        ("https", f"[{host}]" if ":" in host else host, parsed.path, "", "")
    )


def validator_scope(url: str) -> str:
    """Fingerprint the canonical representation without storing its query."""
    canonical = canonical_url(str(_normalized_http_url(url)))
    return hashlib.sha256(canonical.encode()).hexdigest()


def looks_like_html(prefix: bytes) -> bool:
    """Return whether a prefix contains an HTML document marker."""
    return _HTML_TAG.search(prefix[:8192]) is not None


def html_block_reason(prefix: bytes) -> str | None:
    """Identify a soft denial, login page, or challenge in an HTML prefix."""
    if not looks_like_html(prefix):
        return None
    sample = prefix[:65536].lower()
    if _DENIED_TITLE.search(sample):
        return "HTML denial or authentication page"
    if any(
        marker in sample
        for marker in (
            b"/cdn-cgi/challenge-platform/",
            b"cf-chl-",
            b"verify you are human",
            b"captcha-delivery.com",
            b"incapsula incident id",
            b'type="password"',
            b"type='password'",
        )
    ):
        return "HTML challenge or authentication page"
    return None


def _dns_addresses(host: str) -> tuple[str, ...]:
    try:
        records = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        raise NetworkError("Host DNS resolution failed") from None
    return tuple(dict.fromkeys(str(row[4][0]) for row in records))


def _validated_addresses(
    host: str, resolve: Callable[[str], Sequence[str]]
) -> tuple[str, ...]:
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        raw_addresses = resolve(host)
    else:
        raw_addresses = (str(literal),)
    checked: list[str] = []
    for raw in raw_addresses:
        try:
            address = ipaddress.ip_address(raw)
        except ValueError:
            raise NetworkError("DNS returned an invalid address") from None
        if isinstance(address, ipaddress.IPv6Address):
            if address.scope_id is not None:
                raise NetworkError("DNS returned a scoped address")
            if address.ipv4_mapped is not None:
                address = address.ipv4_mapped
        if not address.is_global or any(
            (
                address.is_loopback,
                address.is_link_local,
                address.is_multicast,
                address.is_reserved,
                address.is_unspecified,
            )
        ):
            raise NetworkError("Destination has a non-public IP address")
        checked.append(str(address))
    if not checked:
        raise NetworkError("Host DNS resolution returned no addresses")
    return tuple(checked)


def _retry_seconds(value: str | None) -> float | None:
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            date = email.utils.parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=datetime.UTC)
            seconds = (
                date - datetime.datetime.now(datetime.UTC)
            ).total_seconds()
        except (ValueError, TypeError, OverflowError):
            return None
    return (
        max(0.0, min(seconds, 31_536_000.0)) if math.isfinite(seconds) else None
    )


def _robot_groups(
    source: str,
) -> Iterator[tuple[tuple[str, ...], tuple[tuple[str, str], ...]]]:
    agents: list[str] = []
    rules: list[tuple[str, str]] = []
    for line in source.splitlines():
        field, separator, value = line.split("#", 1)[0].partition(":")
        if not separator:
            continue
        field, value = field.strip().lower(), value.strip()
        if field == "user-agent":
            if rules:
                yield tuple(agents), tuple(rules)
                agents, rules = [], []
            agents.append(value.lower())
        elif agents and field in {"allow", "disallow"}:
            rules.append((field, value))
    if agents:
        yield tuple(agents), tuple(rules)


def _robot_matches(path: str, value: str, anchored: bool) -> bool:
    prefix, *patterns = value.split("*")
    if not path.startswith(prefix):
        return False
    if not patterns:
        return not anchored or path == prefix
    path = path[len(prefix) :]
    if anchored:
        suffix = patterns.pop()
        if not path.endswith(suffix):
            return False
        if suffix:
            path = path[: -len(suffix)]
    position = 0
    for part in patterns:
        position = path.find(part, position)
        if position < 0:
            return False
        position += len(part)
    return True


def _robot_allowed(source: str, parsed: urllib.parse.SplitResult) -> bool:
    groups = tuple(_robot_groups(source))
    agent = "rawvault"
    specific = [rules for agents, rules in groups if agent in agents]
    active = specific or [rules for agents, rules in groups if "*" in agents]
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    # Use percent-encoded URI octets for comparisons. Preserve reserved
    # escapes so that an escaped slash remains distinct from a path separator.
    uri_safe = "/?:@!$&'()+,;=-._~%"
    path = _percent_normalize(urllib.parse.quote(path, safe=uri_safe))
    verdicts: list[tuple[int, bool]] = []
    for rules in active:
        for field, value in rules:
            if not value.startswith("/"):
                continue
            anchored = value.endswith("$")
            value = value.removesuffix("$") if anchored else value
            value = urllib.parse.quote(value, safe=f"{uri_safe}*")
            value = _percent_normalize(value)
            if _robot_matches(path, value, anchored):
                verdicts.append((len(value.replace("*", "")), field == "allow"))
    return max(verdicts, default=(0, True))[1]


def _percent_normalize(value: str) -> str:
    def normalize(match: re.Match[str]) -> str:
        character = chr(int(match[1], 16))
        return character if character in _UNRESERVED else match[0].upper()

    return _PERCENT_OCTET.sub(normalize, value)


class ScopedHttpClient:
    """Scope redirects and network connections to one configured feed."""

    def __init__(
        self,
        settings: rawvault.config.Settings,
        feed: rawvault.config.FeedConfig,
        *,
        rate_per_second: float | None = None,
        transport: httpx.BaseTransport | None = None,
        resolve: Callable[[str], Sequence[str]] = _dns_addresses,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Configure an isolated HTTP client with injectable test boundaries."""
        self._settings = settings
        self._feed = feed
        self._rate = (
            rate_per_second or feed.rate_per_second or settings.rate_per_second
        )
        self._client = httpx.Client(
            headers={
                "User-Agent": settings.user_agent,
                "Accept-Encoding": "identity",
            },
            timeout=httpx.Timeout(
                settings.read_timeout, connect=settings.connect_timeout
            ),
            limits=httpx.Limits(max_keepalive_connections=0),
            trust_env=False,
            transport=transport,
        )
        self._mock_transport = transport is not None
        self._resolve = resolve
        self._monotonic = monotonic
        self._sleep = sleep
        self._pace: dict[str, _HostPace] = {}
        self._robots: dict[str, str] = {}
        self._keyless_only = False
        self.last_hops: tuple[str, ...] = ()
        self.last_status: int | None = None

    def __enter__(self) -> "ScopedHttpClient":
        """Return this feed-scoped HTTP client."""
        return self

    def __exit__(self, *_: object) -> None:
        """Release HTTP resources held by this worker."""
        self._client.close()

    @property
    def hops(self) -> tuple[str, ...]:
        """Return the most recent resource's connection and redirect hosts."""
        return self.last_hops

    def _allow_host(self, host: str) -> None:
        if host in self._feed.allowed_hosts or any(
            host == suffix or host.endswith(f".{suffix}")
            for suffix in self._feed.allowed_host_suffixes
        ):
            return
        raise NetworkError("Destination is outside the feed host allowlist")

    def _pace_host(self, host: str) -> _HostPace:
        pace = self._pace.setdefault(host, _HostPace())
        now = self._monotonic()
        server_wait = pace.retry_at - now
        if server_wait > self._settings.max_retry_after:
            raise NetworkError(
                "Provider Retry-After deadline is still active",
                status=pace.retry_status,
                retry_after=server_wait,
            )
        remaining = max(pace.available_at, pace.retry_at) - now
        if remaining > 0:
            self._sleep(remaining)
        return pace

    def _update_pace(
        self,
        pace: _HostPace,
        started: float,
        status: int,
        retry_after: float | None = None,
    ) -> None:
        now = self._monotonic()
        pace.latency = 0.75 * pace.latency + 0.25 * (now - started)
        if status >= 500 or status == 429 or status == 0:
            pace.failures = min(pace.failures + 1, 6)
        else:
            pace.failures = max(0, pace.failures - 1)
        interval = max(1 / self._rate, 2 * pace.latency) * 2**pace.failures
        pace.available_at = now + interval
        if retry_after is not None and now + retry_after > pace.retry_at:
            pace.retry_at = now + retry_after
            pace.retry_status = status

    def _send(
        self,
        method: str,
        original: httpx.URL,
        host: str,
        headers: Mapping[str, str],
        attempt: int,
        content: bytes | None = None,
    ) -> httpx.Response:
        pace = self._pace_host(host)
        addresses = _validated_addresses(host, self._resolve)
        address = addresses[attempt % len(addresses)]
        # Use the checked address for TCP and preserve the origin's HTTP and
        # certificate identities. No DNS resolution occurs between checks.
        wire_url = (
            original
            if self._mock_transport
            else original.copy_with(host=address)
        )
        self._client.cookies.clear()
        request = self._client.build_request(
            method,
            wire_url,
            content=content,
            headers={
                **headers,
                "Host": f"[{host}]" if ":" in host else host,
            },
            extensions={"sni_hostname": host},
        )
        started = self._monotonic()
        try:
            response = self._client.send(request, stream=True)
        except httpx.TransportError:
            self._update_pace(pace, started, 0)
            raise NetworkError(
                "HTTPS connection failed", transient=True
            ) from None
        except httpx.HTTPError:
            raise NetworkError("HTTPS request failed") from None
        retry_after = (
            _retry_seconds(response.headers.get("Retry-After"))
            if response.status_code in {429, 503}
            else None
        )
        self._update_pace(pace, started, response.status_code, retry_after)
        request.url = original
        return response

    def _request(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        *,
        robots: bool,
        attempt: int,
        trace: bool,
        conditional: ConditionalRequest | None = None,
        content: bytes | None = None,
    ) -> httpx.Response:
        previous_host: str | None = None
        for _ in range(self._settings.max_redirects + 1):
            normalized = _normalized_http_url(url)
            parsed = urllib.parse.urlsplit(str(normalized))
            host = _hostname(parsed)
            if trace:
                self.last_hops += (host,)
            self._allow_host(host)
            if previous_host is not None and previous_host != host:
                headers = {}
            if robots and self._feed.respect_robots:
                self._check_robots(host, parsed)
            hop_headers = dict(headers)
            if (
                conditional is not None
                and conditional.scope is not None
                and conditional.scope == validator_scope(str(normalized))
            ):
                for name, value in zip(
                    _VALIDATORS, (conditional.etag, conditional.last_modified)
                ):
                    if value:
                        hop_headers[name] = value
            response = self._send(
                method, normalized, host, hop_headers, attempt, content
            )
            if trace:
                self.last_status = response.status_code
            if response.status_code not in _REDIRECTS:
                return response
            with contextlib.closing(response):
                if method == "POST":
                    raise NetworkError(
                        "Digest submission redirects are disabled",
                        status=response.status_code,
                    )
                location = response.headers.get("Location")
                if not location:
                    raise NetworkError(
                        "Redirect omitted the Location header",
                        status=response.status_code,
                    )
                url = join_url(str(normalized), location)
                previous_host = host
        raise NetworkError("Redirect limit exceeded", status=self.last_status)

    def _check_robots(
        self, host: str, parsed: urllib.parse.SplitResult
    ) -> None:
        if host not in self._robots:
            authority = f"[{host}]" if ":" in host else host
            response = self._request(
                "GET",
                f"https://{authority}/robots.txt",
                {},
                robots=False,
                attempt=0,
                trace=False,
            )
            with contextlib.closing(response):
                if response.status_code == 200:
                    try:
                        document = self._read(response, 512_000)
                    except httpx.HTTPError:
                        raise NetworkError(
                            "robots.txt response stream failed",
                            status=response.status_code,
                        ) from None
                    if looks_like_html(document):
                        raise NetworkError("robots.txt returned HTML")
                    self._robots[host] = document.decode("utf-8-sig", "replace")
                elif response.status_code in {404, 410}:
                    self._robots[host] = ""
                elif self._feed.allow_unavailable_robots and (
                    response.status_code in {401, 403}
                    and "Retry-After" not in response.headers
                ):
                    self._robots[host] = ""
                else:
                    raise NetworkError(
                        "robots.txt could not be verified",
                        status=response.status_code,
                        retry_after=_retry_seconds(
                            response.headers.get("Retry-After")
                        ),
                    )
        if not _robot_allowed(self._robots[host], parsed):
            raise NetworkError("robots.txt disallows this path")

    @contextlib.contextmanager
    def open(
        self,
        url: str,
        *,
        conditional: ConditionalRequest | None = None,
        headers: Mapping[str, str] | None = None,
        html_index: bool = False,
        method: str = "GET",
        allow_created: bool = False,
        detect_key_rejection: bool = False,
        digest: bytes | None = None,
    ) -> Iterator[httpx.Response]:
        """Open one response with conditional validators and bounded retries."""
        if (method, digest is not None) not in {
            ("GET", False),
            ("HEAD", False),
            ("POST", True),
        } or (digest is not None and len(digest) != 32):
            raise NetworkError("Unsupported HTTP method")
        request_headers = {
            name: value
            for name, value in (headers or {}).items()
            if name.lower() not in _CONTROLLED_HEADERS
        }
        if digest is not None:
            request_headers["Content-Type"] = "application/octet-stream"
        for attempt in range(self._settings.max_attempts):
            self.last_hops = ()
            self.last_status = None
            try:
                response = self._request(
                    method,
                    url,
                    request_headers,
                    robots=html_index,
                    attempt=attempt,
                    trace=True,
                    conditional=conditional,
                    content=digest,
                )
            except NetworkError as error:
                if (
                    not error.transient
                    or attempt + 1 >= self._settings.max_attempts
                ):
                    raise
                self._sleep(self._jitter(attempt))
                continue
            status = response.status_code
            if status == 304 and not any(
                header in response.request.headers for header in _VALIDATORS
            ):
                response.close()
                raise NetworkError(
                    "Upstream returned 304 without matching validators",
                    status=304,
                )
            if status in {200, 304} or (allow_created and status == 201):
                with contextlib.closing(response):
                    try:
                        yield response
                    except httpx.HTTPError:
                        raise NetworkError(
                            "HTTPS response stream failed", status=status
                        ) from None
                return
            with contextlib.closing(response):
                retry_after = _retry_seconds(
                    response.headers.get("Retry-After")
                )
                if detect_key_rejection and self._key_rejected(response):
                    raise _ApiKeyRejectedError(
                        "API key rejected", status=status
                    )
            if (
                (status < 500 and status != 429)
                or attempt + 1 >= self._settings.max_attempts
                or (
                    retry_after is not None
                    and retry_after > self._settings.max_retry_after
                )
            ):
                raise NetworkError(
                    f"Upstream HTTP {status}",
                    status=status,
                    retry_after=retry_after,
                )
            self._sleep((retry_after or 0) + self._jitter(attempt))
        raise NetworkError("Retry budget exhausted")

    def _jitter(self, attempt: int) -> float:
        return random.uniform(
            0, min(2 ** min(attempt, 30), self._settings.max_retry_after)
        )

    def _read(self, response: httpx.Response, byte_limit: int) -> bytes:
        result = bytearray()
        for chunk in iter_identity_bytes(response, self._settings.chunk_size):
            if len(result) + len(chunk) > byte_limit:
                raise NetworkError("Metadata response exceeds its byte limit")
            result.extend(chunk)
        return bytes(result)

    def _key_rejected(self, response: httpx.Response) -> bool:
        media = response.headers.get("content-type", "").split(";", 1)[0]
        if (
            response.status_code not in {401, 403}
            or "x-api-key" not in response.request.headers
            or media.strip().lower() != "application/json"
            or "Retry-After" in response.headers
        ):
            return False
        try:
            payload: object = json.loads(self._read(response, 4096))
        except (httpx.HTTPError, ValueError, RecursionError):
            return False
        if not isinstance(payload, dict):
            return False
        if response.status_code == 401:
            return True
        for name in ("code", "name", "error", "errorMsg", "message"):
            reason = payload.get(name)
            if isinstance(reason, str) and _KEY_REJECTION.search(reason):
                return True
        return False

    def get_json(
        self, url: str, *, headers: Mapping[str, str] | None = None
    ) -> object:
        """Read bounded, explicitly authorized JSON metadata."""
        if not self._feed.api_authorized:
            raise NetworkError("Feed has no documented API authorization")
        keyed = self._feed.allow_keyless_fallback and not self._keyless_only
        if not self._keyless_only:
            try:
                return self._get_json(url, headers, detect_key_rejection=keyed)
            except _ApiKeyRejectedError:
                self._keyless_only = True
                self._rate = (
                    self._feed.rate_per_second or self._settings.rate_per_second
                )
                after = self._monotonic() + 1 / self._rate
                for pace in self._pace.values():
                    pace.available_at = max(pace.available_at, after)
        public_headers = {
            key: value
            for key, value in (headers or {}).items()
            if key.lower() != "x-api-key"
        }
        return self._get_json(url, public_headers)

    def _get_json(
        self,
        url: str,
        headers: Mapping[str, str] | None,
        *,
        detect_key_rejection: bool = False,
    ) -> object:
        with self.open(
            url,
            headers=headers,
            allow_created=True,
            detect_key_rejection=detect_key_rejection,
        ) as response:
            document = self._read(response, self._settings.max_metadata_bytes)
        if looks_like_html(document):
            raise NetworkError("JSON endpoint returned HTML", status=200)
        try:
            result: object = json.loads(document)
        except (UnicodeError, ValueError, RecursionError):
            raise NetworkError(
                "JSON endpoint returned invalid metadata"
            ) from None
        return result

    def get_text(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        robots: bool = True,
    ) -> str:
        """Read bounded public metadata and enforce robots rules by default."""
        if not robots and not self._feed.api_authorized.strip():
            raise NetworkError("HTML robots opt-out requires authorization")
        with self.open(url, headers=headers, html_index=robots) as response:
            document = self._read(response, self._settings.max_metadata_bytes)
        reason = html_block_reason(document)
        if reason:
            raise NetworkError(reason, status=200)
        encoding = response.encoding or "utf-8"
        return document.decode(encoding, errors="replace")


def iter_identity_bytes(
    response: httpx.Response, chunk_size: int
) -> Iterator[bytes]:
    """Yield wire octets and reject unsolicited HTTP content encoding."""
    if (
        response.headers.get("Content-Encoding", "identity").lower()
        != "identity"
    ):
        raise NetworkError(
            "Upstream did not honor identity content encoding",
            status=response.status_code,
        )
    if response.is_stream_consumed:
        # MockTransport can return a response with already-read content.
        body = response.content
        for start in range(0, len(body), chunk_size):
            yield body[start : start + chunk_size]
        return
    yield from response.iter_raw(chunk_size=chunk_size)
