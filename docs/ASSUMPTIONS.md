# Assumptions and limits

## Before unattended ingestion

- Keep R2 and any cold mirror private. The GitHub repository holds code,
  synthetic fixtures and sanitized diagnostics. Archive payloads and
  projections may contain public-register personal data.
- A 200 discovery result verifies reachability and discovery structure at
  that observation time. The archive verifies payload bytes independently.
  Full download success and future publisher availability need their own
  evidence. The [morning report](../MORNING_REPORT.md) records the outcomes.
- The scoped client stops for a robots denial, an unverified robots response,
  an out-of-scope redirect, or an upstream access restriction. Commercial or
  bulk-use permission can differ from a publisher's general terms.
- The local FCC data directory responded 200 to standalone descriptive-UA
  probes, including a 211-byte counts-only sample. The rawvault scoped probe
  recorded HTTP 403 while verifying robots on both the workstation and GitHub.
  A plain workstation request with the same UA returned HTTP 200 and showed
  only a PiplBot restriction. The cause of the scoped request refusal needs
  verification. Keep FCC paused and ask the publisher about approved access.
  Require a successful scoped robots and discovery check from any candidate
  dedicated runner before enabling ingestion. SBA DNS on the workstation was
  also unavailable. [FCC policy](https://data.fcc.gov/robots.txt) · [Hosted audit](https://github.com/mailshreyanshp/rawvault/actions/runs/50970282007)
- The operator approved treating FCC's HTTP 401 or 403 from `robots.txt`
  as an unavailable robots file. An explicit robots rule, `Retry-After`,
  HTTP 429, upstream outage, or failed ZIP or index request still stops the
  crawl. Both scoped FCC directory requests returned HTTP 403 after this
  change. FCC stays audit-only. The configured header is the descriptive
  `rawvault/0.1 (public-record archival crawler)`.
  [FCC public access files](https://wireless.fcc.gov/uls/documentation/pa_intro24.pdf) · [Robots Exclusion Protocol](https://www.rfc-editor.org/rfc/rfc9309.html#section-2.3.1.3)
- Per-feed intervals control eligibility. Tier describes download size and
  operator capacity. Heavy EPA, FCC and Singapore runs need actual-duration
  observations.
- Archive write-once follows local publication locks and provider conditional
  writes. Configure appropriate provider controls for separate credentials and
  administrators. Local clocks should be synchronized for event ordering.
- The cold mirror remains opt-in and needs verified conditional creation for
  single and multipart objects. Failed multipart uploads can remain pending
  until the provider expires incomplete parts. [S3 conditional writes](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html)

## Feed-specific review

| Feed | Review before unattended operation or downstream use |
| --- | --- |
| `sba_7a_504` | Confirm CKAN and HTML fallback from hosted runners. Loan records can include names and addresses. [SBA dataset](https://data.sba.gov/dataset/7a-504-foia) |
| `uk_fhrs` | Review latitude/longitude attribution and redistribution rights. `LocalAuthorityBusinessID` is authority-scoped and may be reused. [Food Standards Agency open data](https://ratings.food.gov.uk/open-data) |
| `uk_charity_commission` | Public-register files may contain personal names and contact details. Review retention and redistribution rights independently of the open licence. [Charity Commission register download](https://register-of-charities.charitycommission.gov.uk/register/full-register-download) |
| `epa_echo_frs` | Review rights for federal and state component datasets, file ceilings, and their environmental data limitations. [EPA downloads](https://echo.epa.gov/tools/data-downloads) |
| `openfda` | FDA generally dedicates its openFDA materials to the public domain with CC0, subject to marked exceptions and third-party material including GMDN terms. The default scope excludes `drug/event`. [FDA terms](https://open.fda.gov/terms/) |
| `fcc_uls` | Raw EN records can include names and mailing addresses. Verify both daily and complete availability on the selected runner. Daily archives can contain a counts-only empty delta. [FCC ULS dataset](https://opendata.fcc.gov/Wireless/FCC-Universal-Licensing-System-ULS-/x28i-i4z4) |
| `ca_grants_offered` | `ContactInfo` may identify people. Confirm CKAN fallback and current approved CDN when the publisher changes the resource. [California Grants Portal](https://www.grants.ca.gov/) |
| `sg_acra_col2` | Review personal-data exclusions and source attribution. The source notes Companies Act s.12(2A) omissions. Verify keyless availability, optional production key, and rotating ticket host. [Singapore Open Data Licence](https://data.gov.sg/open-data-licence) |

### EPA sign-off

EPA supplies bulk archives for larger transfers and describes the Exporter
as refreshed weekly. ECHO combines EPA records with state, tribal, local and
regulated-party data. Its data-use page disclaims coverage and accuracy
guarantees and warns about automated queries. FRS likewise links EPA and state
systems. The generic EPA copyright disclaimer says individual works can
carry different conditions. The operator approved weekly private archiving
from the two public bulk links. Review component-specific rights before
redistribution. Scoped discovery returned HTTP 200 with both ZIP targets.
[EPA downloads](https://echo.epa.gov/tools/data-downloads) · [ECHO data use](https://echo.epa.gov/resources/echo-data/about-the-data) · [FRS sources](https://www.epa.gov/frs/frs-data-sources) · [EPA disclaimers](https://www.epa.gov/web-policies-and-procedures/epa-disclaimers)

### Singapore change detection

All 27 child metadata timestamps in the December 2026 sample fell between
`2026-12-15T15:37:48+08:00` and `2026-12-15T15:39:36+08:00`. The publisher
says the collection updates monthly. Its recurring release day and hour need
verification. Due probes compare child versions and locators. An unchanged
collection uses just one metadata request. The adapter makes at most four
poll requests per changed child. For all 27 children that is one collection
request and 135 download-API requests, with 134 intervals of 14 seconds
at the public rate. The 60-minute worker limit covers 31m16s of pacing and allows
headroom for request latency and downloads. Network retries can still consume
that headroom. [ACRA collection](https://data.gov.sg/collections/2/view) · [Collection metadata](https://api-production.data.gov.sg/v2/public/api/collections/2/metadata?withDatasetMetadata=true) · [Download API](https://guide.data.gov.sg/developer-guide/dataset-apis/download-dataset)

GitHub `SG_API_KEY` is optional. The feed uses the public request interval
even with a key because the provider returned successful metadata and poll
responses with a deliberately invalid key. On a structured authentication
rejection, the worker removes the key and uses the documented anonymous API
for the rest of the run. Rate-limit and access-block responses keep their
ordinary failure and retry behavior. [Public API rates](https://guide.data.gov.sg/developer-guide/api-overview/api-rate-limits)

### U.S. government API keys

The current U.S. feeds archive official bulk objects. Their configured
discovery and file endpoints use public access. `DATA_GOV_API` and
`FCC_API_KEY` stay in GitHub and are unused by these routes. The
api.data.gov key is documented for participating API routes. The FCC ULS
catalog is a link asset with no rows and points to public ZIP directories.
Those directories have no verified key contract.
[api.data.gov developer manual](https://api.data.gov/docs/developer-manual/) · [FCC ULS catalog](https://opendata.fcc.gov/Wireless/FCC-Universal-Licensing-System-ULS-/x28i-i4z4/about_data)

## Speculative feeds

- NESO checks use a 12–48 hour interval. CKAN `datapackage_show` identifies the
  current CSV in the resource's `path` field. `resource_show` provides the
  `url` fallback. The feed starts from `api.neso.energy` and follows only
  the observed export CDN allowlist. The current CSV labels the unique
  identifier as `Project ID`. Attribution is “Supported by National Energy
  SO Open Data.” [NESO licence](https://www.neso.energy/data-portal/neso-open-licence)
- FSIS publishes both directories weekly. Inactive records leave the
  public directory after three years. The active JSON and the inactive CSV
  are separate resources. The scoped directory request returned HTTP 403 on
  `robots.txt` locally, so ingestion is paused and the audit still reports
  reachability. Business addresses and telephone numbers may identify sole
  proprietors. [FSIS announcement](https://content.govdelivery.com/accounts/USFSIS/bulletins/421ed67)
- San Francisco checks `rowsUpdatedAt` at 6–24 hour intervals. Denver uses
  12–48 hours. Each archives the full CSV when the publisher's row timestamp or
  export URL changes. The DataSF July 6, 2026 Prop M change dropped NAICS
  descriptions and retained the self-reported code. Colorado's Denver
  dataset is Public Domain and a BFN can cover multiple license locations.
  Both snapshots can include addresses that identify individuals.
  [San Francisco dataset](https://data.sf.gov/Economy-and-Community/Registered-Business-Locations-San-Francisco/g8m3-pdis) · [Denver dataset](https://data.colorado.gov/Business/Active-Business-Licenses-Denver/s9wt-dsfz/data)
- GIE uses the `x-key` HTTP header and the current API's `from` and `to`
  gas-day parameters. The adapter caps pagination, checks that returned gas
  days fall inside the requested window, and excludes IIP outage notices.
  Attribution is “Source: GIE (Gas Infrastructure Europe) AGSI/ALSI.”
  The poller includes due GIE probes once `GIE_API_KEY` exists. The planner
  receives a presence flag. Only the GIE worker receives the key.
  [GIE API manual](https://www.gie.eu/transparency-platform/GIE_API_documentation_v007.pdf) · [GIE IIP scope](https://elsa.gie.eu/)
- California ABC and NLR AFDC remain on the hold list. The California ABC
  report links to `https://www.abc.ca.gov/wp-content/uploads/DailyExport-CSV.zip`.
  The manual endpoint audit can inspect its response headers without fetching
  the ZIP. The old NLR `terms.html` URL returned HTTP 404. The current NLR
  terms say the covered data and code “may be used for any purpose whatsoever”
  and prohibit using the provider names to endorse the downstream user.
  [California ABC licensing reports](https://www.abc.ca.gov/licensing/licensing-reports/) · [NLR Developer Network terms](https://developer.nlr.gov/terms/)

## Operational expectations

- GitHub schedules use UTC and can run late or be skipped under hosted load.
  Keepalive maintains visible activity when the default branch is writable.
  [GitHub schedule behavior](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)
- Action references are pinned by commit when the upstream tag resolves from
  the authenticated `gh api` lookup. If offline verification necessitates a
  version tag, resolve that tag through `gh api repos/OWNER/REPO/commits/TAG`,
  replace it with the resulting commit SHA, and review the action changes.
- The SQLite catalog is a replayable view. Deterministic replay means
  equivalent logical records and derived manifests, independent of the
  runtime SQLite build or WAL checkpoint behavior.
- A configured Healthchecks endpoint is optional and a failed check-in
  does not affect archive integrity. The repository variable gates unattended
  ingest until production credentials and access have been verified.
