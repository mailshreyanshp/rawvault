# rawvault morning report

**Live end-to-end on R2**

GitHub CI passed. GitHub-hosted discovery succeeded for seven feeds. FCC stopped at HTTP 403 while checking `robots.txt` on both cadences. A GitHub runner archived **6,695,926 bytes** from California Grants, read the R2 blob back and verified its full SHA-256. Catalog compaction rebuilt the remote ledger and published a private snapshot.

**Feed access update.** The operator approved weekly private EPA archiving.
FCC remains audit-only. After the approved unavailable-robots exception,
the scoped workstation probe reached both FCC directory URLs and each
returned HTTP 403. Singapore accepts the optional Actions secret `SG_API_KEY`
and can use its public API at public pacing. See [assumptions](docs/ASSUMPTIONS.md).

## Deployment evidence

| Check | Observed result | Evidence |
| --- | --- | --- |
| Repository | Public `mailshreyanshp/rawvault`, branch `main` | [Repository](https://github.com/mailshreyanshp/rawvault) |
| CI | Passed on the reviewed source commit `7e3e66f` | [Initial CI](https://github.com/mailshreyanshp/rawvault/actions/runs/50892482669) · [Review CI](https://github.com/mailshreyanshp/rawvault/actions/runs/50969391241) |
| Hosted endpoint audit | Nine probe rows for eight feeds. Failed on FCC as designed. | [Initial audit](https://github.com/mailshreyanshp/rawvault/actions/runs/50892474832) · [Review audit](https://github.com/mailshreyanshp/rawvault/actions/runs/50969454402) · [FCC issue](https://github.com/mailshreyanshp/rawvault/issues/1) |
| Private R2 | `rawvault-prod`, Standard, APAC. Wrangler verified `r2.dev` disabled and zero custom domains. `getplaincopy.com` remains operator-managed. | [R2 dashboard](https://dash.cloudflare.com/?to=/:account/r2/overview) |
| R2 ingest | California archived 6,695,926 bytes. The first and reviewed runs each reported `checked=1`, `failed=[]`, `full_hash=true`. | [Initial smoke](https://github.com/mailshreyanshp/rawvault/actions/runs/50969023434) · [Review smoke](https://github.com/mailshreyanshp/rawvault/actions/runs/50969457154) |
| R2 compaction | Passed twice. Final replay restored 2 events, 2 observations, and 1 unique blob. Published the private catalog, manifests, state, index and verified `_complete.json` marker. | [Initial compaction](https://github.com/mailshreyanshp/rawvault/actions/runs/50969137646) · [Review compaction](https://github.com/mailshreyanshp/rawvault/actions/runs/50969539980) |

The operator installed `VAULT_CLOUD_ACCESS_KEY_ID`, `VAULT_CLOUD_SECRET_ACCESS_KEY` and `VAULT_CLOUD_ENDPOINT` after Wrangler OAuth received HTTP 403 / Cloudflare code `9109` on the official token-creation API. The workflow consumes these three settings. The GitHub secret inventory also includes `R2_TOKEN_VALUE`. `VAULT_STORAGE_MODE` is `s3_compat`, with bucket `rawvault-prod` and region `auto`. See the [schedule follow-up](PROGRESS.md#scheduled-ingestion-follow-up) for current feed eligibility. The weekly endpoint audit and twice-monthly keepalive are configured independently.

## Eight-feed hosted audit

Statuses below are GitHub-hosted discovery results. Smoke sizes explicitly marked local were measured on the operator host and passed `verify-vault --full-hash`.

| Feed | Discovery URL | HTTP status | Redirect hosts | Datacenter-IP OK? | Smoke download / bytes | Caveat |
| --- | --- | --- | --- | --- | --- | --- |
| `sba_7a_504` | [SBA FOIA](https://data.sba.gov/dataset/7a-504-foia) | 200 | None observed | Yes, HTML fallback | — | Local DNS failed. Verify CKAN independently. Borrower names and addresses may be present. |
| `uk_fhrs` | [FSA open data](https://ratings.food.gov.uk/open-data) | 200 | None observed | Yes, discovery | — | Bulk Azure host and one authority XML verified separately from the workstation. Check Lat/Lon redistribution and possible home addresses. |
| `uk_charity_commission` | [Full register](https://register-of-charities.charitycommission.gov.uk/register/full-register-download) | 200 after redirect | Same Charity Commission host | Yes, discovery | — | Default charity JSON ZIP. Public-register personal names and contact details. |
| `epa_echo_frs` | [EPA downloads](https://echo.epa.gov/tools/data-downloads) | 200 | None observed | Yes, discovery | — | Two ZIP targets discovered. Review component rights. Scheduled matrices exclude this feed while `license_review_required` is set. |
| `openfda` | [Bulk inventory](https://api.fda.gov/download.json) | 200 | None observed | Yes, discovery | Local `drug/shortages`, 454,990 bytes | `drug/event` excluded. Review FDA terms and marked third-party exceptions. |
| `fcc_uls` | [Daily](https://data.fcc.gov/download/pub/uls/daily/) · [Complete](https://data.fcc.gov/download/pub/uls/complete/) | Robots 403, both | None observed | Blocked in scoped runner | — | Directory discovery stopped at robots. Separate workstation probe observed a 211-byte counts-only ZIP. EN records can contain names and mailing addresses. |
| `ca_grants_offered` | [CKAN resource](https://publish.data.ca.gov/api/3/action/resource_show?id=111c8c88-21f6-453c-ae2c-b4785a0624f5) | 200 | None in discovery. Pinned US R2 host on download. | Yes, discovery and archive | R2, 6,695,926 bytes | The `ContactInfo` column can identify people. The publisher download host is pinned exactly. |
| `sg_acra_col2` | [Collection metadata](https://api-production.data.gov.sg/v2/public/api/collections/2/metadata?withDatasetMetadata=true) | 200 | None in discovery | Yes, 27 CSVs discovered | Local partition X, 4,329,421 bytes | Keyless initiate and poll verified locally. Keep registered names and addresses private. Review Companies Act s.12(2A) omissions and attribution. |

## Independent audit

| Known answer | Result | Evidence |
| --- | --- | --- |
| 1. Core is feed-agnostic | PASS | Exact scan of production feed IDs in `src/rawvault/*.py` was clean. The ninth-feed integration test archives a new paginated feed through the CLI. |
| 2. Worker receives only approved environment | PASS | A real child tested in `test_worker_isolation.py` saw only its declared secret and runtime values. Cloud, Healthchecks, GitHub and sibling names were absent. |
| 3. Copy-only archive operations | PASS | Source and script review confirmed conditional object creation and copy-only mirror commands. No blob-delete calls. |
| 4. Ledger-only recovery | PASS | Rebuilding after removing an isolated copy of `catalog.db` restored 3 blobs, 4 observations, 3 feed states and 3 frontier entries. The provenance index hash matched. |
| 5. Python style and types | PASS | Ruff lint and format, strict mypy and exact 80-column, AST import and import-time filesystem checks passed. Python 3.12 ran 73 offline tests and 12 subtests. |
| 6. Licensing, PII and signed URLs | PASS | EPA license flag, FHRS Lat/Lon caveat and Charity personal-name classification are present. The worker removes query strings from final download provenance. |
| 7. Git contents and workflow access | PASS | Gitleaks scanned history. Historical paths and synthetic fixtures were reviewed. Actionlint passed. Write permissions are scoped to the audit diagnostic issue and keepalive heartbeat jobs. |

The review also fixed three recovery cases. Cloud ledger publication now completes before local state advances. Conditional validators are scoped to the final representation and unsolicited HTTP 304s fail. Provider `Retry-After` deadlines carry across resources on a host. Old ledger events replay without conversion.

## Operator commands

The R2 credentials are already active. For rotation, select the same Cloudflare account and open **R2 object storage → Account Details → API Tokens → Manage → Create Account API token**. Choose **Object Read & Write** and scope it to `rawvault-prod`. Paste the displayed values into the prompts. [Cloudflare R2 authentication](https://developers.cloudflare.com/r2/api/tokens/)

```powershell
$repo = 'mailshreyanshp/rawvault'
gh secret set VAULT_CLOUD_ACCESS_KEY_ID --repo $repo
gh secret set VAULT_CLOUD_SECRET_ACCESS_KEY --repo $repo
gh secret set VAULT_CLOUD_ENDPOINT --repo $repo
gh variable set VAULT_CLOUD_BUCKET --repo $repo --body rawvault-prod
gh variable set VAULT_CLOUD_REGION --repo $repo --body auto
gh variable set VAULT_STORAGE_MODE --repo $repo --body s3_compat
```

This runs a bounded R2 smoke, then dispatches compaction on success.

```powershell
$repo = 'mailshreyanshp/rawvault'
$runUrl = gh workflow run ingest-feed.yml --repo $repo --ref main `
  -f feed=ca_grants_offered -f cadence=daily -f max_bytes=16000000 `
  -f verify_full_hash=true
if ($LASTEXITCODE -eq 0 -and $runUrl -match '/runs/(\d+)$') {
  gh run watch $Matches[1] --repo $repo --exit-status
  if ($LASTEXITCODE -eq 0) {
    gh workflow run compact-catalog.yml --repo $repo --ref main
  }
}
```

Optional Singapore key and Healthchecks. Use a production Singapore key. Keep the Healthchecks setup to at most 20 checks.

```powershell
$repo = 'mailshreyanshp/rawvault'
gh secret set SG_API_KEY --repo $repo
gh secret set HEALTHCHECKS_PING_URL --repo $repo
```

Optional Backblaze B2. Create a private bucket and bucket-scoped application key with list, read and write capabilities. Leave delete capability off. Keep the mirror disabled until the endpoint is proven to preserve conditional creation for both single-part and multipart uploads. [Cloud migration runbook](docs/CLOUD_MIGRATION.md)

```powershell
$repo = 'mailshreyanshp/rawvault'
gh secret set VAULT_MIRROR_ACCESS_KEY_ID --repo $repo
gh secret set VAULT_MIRROR_SECRET_ACCESS_KEY --repo $repo
gh secret set VAULT_MIRROR_ENDPOINT --repo $repo
```

Activate the mirror after confirming conditional creation with the provider.

```powershell
$repo = 'mailshreyanshp/rawvault'
gh variable set VAULT_MIRROR_REGION --repo $repo --body (Read-Host 'B2 region')
gh variable set VAULT_MIRROR_CONDITIONAL_PUT_VERIFIED --repo $repo --body 1
gh variable set VAULT_MIRROR_BUCKET --repo $repo --body (Read-Host 'Private B2 bucket')
```

## Before enabling unattended ingestion

- Resolve FCC directory access through the publisher before enabling the feed. Review EPA component rights before redistribution. The repo variable `RAWVAULT_SCHEDULES_ENABLED` gates the daily, weekly and monthly ingest jobs.
- Hosted discovery does not establish successful downloads for every partition. California is the verified R2 smoke path. SBA CKAN, the California fallback payload, FCC complete, heavy EPA archives and the remainder of the UK, FDA and Singapore bulk scope need their own production download evidence.
- Review the source-specific license, PII, attribution and retained snapshot limits in the audit table and assumptions. Keep archive payloads and catalog projections private. Keep adapter code trusted and reviewed. Process isolation constrains environment and failures, while running under the operator's filesystem identity.
- Use one active writer per feed across local and hosted runners. Review disk, runner and storage budgets for heavy feeds, provider cleanup of abandoned multipart uploads, and the B2 conditional-write requirement. [Full assumptions](docs/ASSUMPTIONS.md) · [Runbook](docs/RUNBOOK.md)
