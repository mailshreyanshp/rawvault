"""Test lightweight publisher scopes, archive boundaries and exact bytes."""

import hashlib
import io
import pathlib
import unittest
import unittest.mock
import zipfile

import httpx
import pytest

import rawvault.catalog
import rawvault.config
import rawvault.contracts
import rawvault.net
import rawvault.registry
import rawvault.runner
import rawvault.storage.base
import rawvault.worker

_ROOT = pathlib.Path(__file__).parents[2]
_NPPES = {
    "cms_nppes_weekly": "NPPES_Data_Dissemination_122826_010327_Weekly_V2.zip",
    "cms_nppes_deactivation": "NPPES_Deactivated_NPI_Report_010427_V2.zip",
}
_NEW = frozenset(
    {
        *_NPPES,
        "tx_tabc_delinquent",
        "ca_edd_warn",
        "cms_hpt_cmp",
        "fmcsa_motus_insur_delta",
        "fmcsa_motus_revoke_suspend_delta",
        "fmcsa_motus_insur_full",
        "fmcsa_motus_revoke_suspend_full",
    }
)
_INSUR = "fmcsa_motus_insur_delta"
_WARN = "ca_edd_warn"
_PRIVATE_MARKER = "synthetic-do-not-log-row-value"


def test_feed_boundaries() -> None:
    """Validate manifests, gate held feeds and exclude out-of-scope catalogs."""
    feeds = rawvault.registry.discover(_ROOT)
    check = unittest.TestCase()
    check.assertTrue(_NEW.issubset(feeds))
    check.assertFalse({"fr_ademe_syderep", "cy_drcor"}.intersection(feeds))
    check.assertFalse(any(name.startswith("faa_") for name in feeds))
    check.assertTrue(feeds["tx_tabc_delinquent"].license_review_required)
    for name in _NEW:
        feed = feeds[name]
        check.assertTrue(feed.respect_robots)
        check.assertTrue(feed.allowed_hosts)
        check.assertFalse(feed.allowed_host_suffixes)
        check.assertNotIn("*", "".join(feed.license_allowed_hosts))
        check.assertIsNotNone(feed.max_bytes)
        if name.endswith("_full"):
            check.assertFalse(feed.enabled)
            check.assertTrue(feed.license_review_required)
    check.assertLessEqual(
        sum(feed.enabled and "warn" in feed.tags for feed in feeds.values()), 3
    )
    for path in (_ROOT / "src/rawvault").rglob("*.py"):
        if "feeds" not in path.relative_to(_ROOT / "src/rawvault").parts:
            code = path.read_text(encoding="utf-8")
            check.assertFalse(any(name in code for name in _NEW), str(path))


@pytest.mark.parametrize("feed_id", tuple(_NPPES))
def test_nppes_rejects_full_insecure_and_foreign_links(feed_id: str) -> None:
    """Select the newest allowed subtype across a year boundary."""
    feed, adapter = rawvault.registry.load(_ROOT, feed_id)
    context = unittest.mock.Mock(spec=rawvault.contracts.FeedContext)
    context.config = feed
    context.get_text.return_value = (
        """
    <a href="NPPES_Data_Dissemination_January_2027_V2.zip">Full file</a>
    <a href="NPPES_Data_Dissemination_122126_122726_Weekly_V2.zip">Old week</a>
    <a href="NPPES_Deactivated_NPI_Report_121426_V2.zip">Old month</a>
    <a href="NPPES_Data_Dissemination_122826_010327_Weekly_V2.zip">Week</a>
    <a href="NPPES_Deactivated_NPI_Report_010427_V2.zip">Month</a>
    <a href="NPPES_Deactivated_NPI_Report_023127_V2.zip">Impossible date</a>
    """
        '<a href="http://download.cms.gov/nppes/'
        'NPPES_Deactivated_NPI_Report_020127_V2.zip">Insecure</a>'
        '<a href="https://other.example/nppes/'
        'NPPES_Data_Dissemination_010427_011027_Weekly_V2.zip">Foreign</a>'
    )
    targets = tuple(adapter.discover(context))
    check = unittest.TestCase()
    check.assertEqual(len(targets), 1)
    check.assertEqual(
        targets[0].url, "https://download.cms.gov/nppes/" + _NPPES[feed_id]
    )
    context.get_text.return_value = (
        '<a href="NPPES_Data_Dissemination_January_2027_V2.zip">Full file</a>'
    )
    with pytest.raises(ValueError, match="No eligible NPPES"):
        adapter.discover(context)


def test_rotated_warn_link_uses_current_label_and_exact_host() -> None:
    """Find a rotated workbook even when historic and spoofed links appear."""
    feed, adapter = rawvault.registry.load(_ROOT, _WARN)
    context = unittest.mock.Mock(spec=rawvault.contracts.FeedContext)
    context.config = feed
    context.get_text.return_value = """
    <a href="https://other.example/warn.xlsx">Latest WARN report</a>
    <a href="http://edd.ca.gov/warn.xlsx">Latest WARN report</a>
    <a href="/archive.pdf">Previous WARN report</a>
    <a href="/workbooks/warn_report_2027.xlsx">Latest WARN report (XLSX)</a>
    """
    target = tuple(adapter.discover(context))[0]
    unittest.TestCase().assertEqual(
        target.url, "https://edd.ca.gov/workbooks/warn_report_2027.xlsx"
    )


def _synthetic_payload(
    feed_id: str,
) -> tuple[rawvault.contracts.ResourceFormat, bytes]:
    if feed_id == _INSUR:
        return "csv", (
            "DOCKET_NUMBER,USDOT_NUMBER,POLICY_NO\n"
            f"synthetic,0,{_PRIVATE_MARKER}\n"
        ).encode()
    sink = io.BytesIO()
    with zipfile.ZipFile(sink, mode="w") as workbook:
        workbook.writestr("[Content_Types].xml", "<Types/>")
        workbook.writestr("xl/workbook.xml", "<workbook/>")
    return "zip", sink.getvalue()


@pytest.mark.parametrize("feed_id", (_INSUR, _WARN))
def test_new_formats_preserve_bytes_and_skip_repeat(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, feed_id: str
) -> None:
    """Exercise the controller and CAS with both new export types."""
    feed, adapter = rawvault.registry.load(_ROOT, feed_id)
    content_format, payload = _synthetic_payload(feed_id)
    target = rawvault.contracts.FetchTarget(
        "resource", f"https://{feed.allowed_hosts[0]}/download", content_format
    )
    settings = rawvault.config.Settings(max_attempts=1, min_free_bytes=0)
    methods: list[str] = []

    def reply(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return httpx.Response(
            304 if request.headers.get("If-None-Match") else 200,
            headers={
                "ETag": '"same"',
                "Last-Modified": "Tue, 22 Dec 2026 08:00:00 GMT",
                "Content-Length": str(len(payload)),
            },
            content=payload if request.method == "GET" else b"",
        )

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
            transport=httpx.MockTransport(reply),
            resolve=lambda _: ("93.184.216.34",),
            sleep=lambda _: None,
        ) as client:
            context = rawvault.worker.Context(settings, feed, request, client)
            result = rawvault.worker._download(
                context, client, adapter, request, target, staging / "0.part"
            )
        return rawvault.worker.Outcome(observations=(result,))

    monkeypatch.setenv("VAULT_STORAGE_MODE", "local")
    monkeypatch.setattr(rawvault.runner, "_worker", worker)
    first, repeat = (
        rawvault.runner.run(
            _ROOT, tmp_path, settings, feed, rawvault.worker.Request()
        )
        for _ in range(2)
    )
    digest = hashlib.sha256(payload).hexdigest()
    path = tmp_path / rawvault.storage.base.blob_key(digest)
    check = unittest.TestCase()
    check.assertEqual(first.observations[0].sha256, digest)
    check.assertEqual(path.read_bytes(), payload)
    check.assertEqual(repeat.observations[0].status, "unchanged")
    check.assertEqual(
        rawvault.catalog.blobs(tmp_path), ((digest, len(payload)),)
    )
    check.assertEqual(
        methods, ["GET", "HEAD"] if feed.probe_head else ["GET", "GET"]
    )


@pytest.mark.parametrize("feed_id", (_INSUR, _WARN))
@pytest.mark.parametrize("danger", ("too_large", "redirect", "private"))
def test_new_exports_refuse_oversize_and_out_of_scope(
    tmp_path: pathlib.Path, feed_id: str, danger: str
) -> None:
    """Respect byte caps and network scope, with no body values in errors."""
    feed, adapter = rawvault.registry.load(_ROOT, feed_id)
    content_format, payload = _synthetic_payload(feed_id)
    target = rawvault.contracts.FetchTarget(
        "resource", f"https://{feed.allowed_hosts[0]}/download", content_format
    )
    settings = rawvault.config.Settings(max_attempts=1)

    def reply(request: httpx.Request) -> httpx.Response:
        if danger == "redirect":
            return httpx.Response(
                302,
                headers={
                    "Location": f"https://unapproved.example/{_PRIVATE_MARKER}",
                },
            )
        return httpx.Response(200, content=payload)

    request = rawvault.worker.Request(max_bytes=24)
    with rawvault.net.ScopedHttpClient(
        settings,
        feed,
        transport=httpx.MockTransport(reply),
        resolve=lambda _: (
            ("127.0.0.1",) if danger == "private" else ("93.184.216.34",)
        ),
        sleep=lambda _: None,
    ) as client:
        result = rawvault.worker._download(
            rawvault.worker.Context(settings, feed, request, client),
            client,
            adapter,
            request,
            target,
            tmp_path / "0.part",
        )
    check = unittest.TestCase()
    check.assertEqual(result.status, "failed")
    check.assertIsNone(result.sha256)
    check.assertNotIn(_PRIVATE_MARKER, result.model_dump_json())


@pytest.mark.parametrize("feed_id", ("cms_hpt_cmp", _WARN))
def test_new_archives_check_robots_before_opening_payload(
    tmp_path: pathlib.Path,
    feed_id: str,
) -> None:
    """Stop a page or workbook download when its path is disallowed."""
    feed, adapter = rawvault.registry.load(_ROOT, feed_id)
    target = rawvault.contracts.FetchTarget(
        "resource",
        feed.discovery_url,
        "zip" if feed_id == _WARN else "html",
        check_robots=feed_id == _WARN,
    )
    urls: list[str] = []

    def reply(request: httpx.Request) -> httpx.Response:
        urls.append(request.url.path)
        return httpx.Response(200, text="User-agent: *\nDisallow: /\n")

    settings = rawvault.config.Settings(max_attempts=1)
    request = rawvault.worker.Request()
    with rawvault.net.ScopedHttpClient(
        settings,
        feed,
        transport=httpx.MockTransport(reply),
        resolve=lambda _: ("93.184.216.34",),
        sleep=lambda _: None,
    ) as client:
        result = rawvault.worker._download(
            rawvault.worker.Context(settings, feed, request, client),
            client,
            adapter,
            request,
            target,
            tmp_path / "cmp.part",
        )
    check = unittest.TestCase()
    check.assertEqual(urls, ["/robots.txt"])
    check.assertEqual(result.status, "failed")
