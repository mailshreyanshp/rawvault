"""Exercise isolated FHRS bulk and per-authority discovery."""

import pathlib
import unittest
from collections.abc import Mapping

import rawvault.config
import rawvault.contracts
import rawvault.feeds.uk_fhrs

_FIXTURES = pathlib.Path("tests/fixtures/uk_fhrs")


class _Context:
    def __init__(self, codes: tuple[str, ...] = ()) -> None:
        self.config = rawvault.config.FeedConfig(
            feed_id="uk_fhrs",
            pattern="direct_file",
            discovery_url="https://ratings.food.gov.uk/open-data",
            allowed_hosts=("ratings.food.gov.uk",),
            license="Synthetic license",
            options={"authority_codes": codes},
        )
        self.settings = rawvault.config.Settings()
        self.profile: str | None = None
        self.robots_enforced = False

    def get_text(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        robots: bool = True,
    ) -> str:
        """Serve the synthetic published index and remember robots policy."""
        self.robots_enforced = robots
        return (_FIXTURES / "index.html").read_text(encoding="utf-8")

    def join_url(self, base: str, url: str) -> str:
        """Resolve the fixture's same-origin and absolute links."""
        if url.startswith("https://"):
            return url
        return base.removesuffix("/open-data") + url

    def get_json(
        self, url: str, *, headers: Mapping[str, str] | None = None
    ) -> object:
        """Reject JSON requests from this HTML-discovered feed."""
        raise AssertionError("FHRS discovery did not use its HTML index")

    def env(self, name: str) -> str | None:
        """Return no secrets in a synthetic context."""
        return None

    def state(
        self, resource_id: str
    ) -> rawvault.contracts.FeedStateSnapshot | None:
        """Start without archived history."""
        return None


class FhrsTest(unittest.TestCase):
    """Validate the FSA link choices and staged schema checks."""

    def test_bulk(self) -> None:
        """Discover the English bulk CSV with its FHRS business keys."""
        ctx = _Context()
        adapter = rawvault.feeds.uk_fhrs.ADAPTER
        (target,) = adapter.discover(ctx)
        self.assertTrue(ctx.robots_enforced)
        self.assertEqual(
            (target.resource_id, target.format), ("all_authorities", "csv")
        )
        self.assertEqual(adapter.resolve(ctx, target).url, target.url)
        self.assertTrue(
            adapter.post_check(ctx, target, _FIXTURES / "bulk.csv").accepted
        )

    def test_local_authority(self) -> None:
        """Select the configured authority and the English XML variant."""
        ctx = _Context(("999",))
        adapter = rawvault.feeds.uk_fhrs.ADAPTER
        (target,) = adapter.discover(ctx)
        self.assertEqual(
            (target.resource_id, target.format), ("authority/999", "xml")
        )
        self.assertTrue(target.url.endswith("/FHRS999en-GB.xml"))
        self.assertTrue(
            adapter.post_check(
                ctx, target, _FIXTURES / "authority.xml"
            ).accepted
        )

    def test_missing_local_authority(self) -> None:
        """Fail discovery when a requested partition disappears."""
        with self.assertRaisesRegex(ValueError, "authority XML is missing"):
            rawvault.feeds.uk_fhrs.ADAPTER.discover(_Context(("998",)))
