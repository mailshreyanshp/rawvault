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
  recorded HTTP 403 while verifying robots. SBA domain DNS on the operator
  host was unavailable at the original test. Treat hosted runner observations
  independently and review these feeds before enabling unattended jobs.
- Per-feed tier and cadence guide scheduling and operator planning. EPA
  requires component-license review before unattended ingestion. Heavy weekly
  FCC and Singapore runs need capacity and actual-duration observations.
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
