# rawvault progress

| Milestone | Status | Evidence |
| --- | --- | --- |
| M0 | Local gate passed | Python 3.14.4, uv 0.14.0, 175,095,726,080 bytes free on `D:`. `uv sync --extra dev --extra cloud` installed 43 packages. Authenticated GitHub lookup did not find `mailshreyanshp/rawvault`. Wrangler 4.176.2 authenticated from a workspace-local npm cache. In the selected `personal` account, R2 bucket listing returned Cloudflare error `10042` and asked for dashboard enablement. |
| M1 | Passed | Ruff lint and format, strict mypy, 50 offline tests and 12 subtests, plus `validate-feeds`, `doctor`, `list-feeds`, and `status`. Zero production feeds in this milestone. Synthetic ninth paginated adapter archived and passed full-hash verification. |
| M2 | Offline gate passed | Eight feed pairs validated. Scoped local discovery found six feeds. FCC stopped at robots HTTP 403, and SBA stopped at DNS resolution. California, FDA shortages and Singapore partition X archived 6,695,926, 454,990 and 4,329,421 bytes respectively. `verify-vault --full-hash` checked all three successfully. |
| M3 | Passed | All 18 workflow and configuration YAML files parsed. Actionlint 1.7.12 passed. Locked Python 3.12.16 passed 68 offline tests, 12 subtests and all eight feed declarations. Actions are pinned to verified commits. Archive schedules require explicit enablement. |
| M4 | Live on R2 | Pre-push Gitleaks and historical path/fixture scans passed. [CI passed](https://github.com/mailshreyanshp/rawvault/actions/runs/50892482669). The [hosted endpoint audit](https://github.com/mailshreyanshp/rawvault/actions/runs/50892474832) checked eight feeds and reported FCC robots HTTP 403 in [issue #1](https://github.com/mailshreyanshp/rawvault/issues/1). `rawvault-prod` has `r2.dev` disabled and no custom domains. Wrangler OAuth returned HTTP 403 / code `9109` for token creation. The operator installed the three required secrets. [California ingest](https://github.com/mailshreyanshp/rawvault/actions/runs/50969023434) verified one remote blob by full SHA-256, and [compaction](https://github.com/mailshreyanshp/rawvault/actions/runs/50969137646) published a verified private snapshot. |
| M5 | Passed | Independent source, fixture, workflow and history checks passed. Rebuilt an isolated copy of the real local ledger after removing its catalog and recovered 3 blobs, 4 observations, 3 feed states and 3 frontier entries with identical provenance output. Fixed cloud publication ordering, representation-scoped conditional requests and cross-resource Retry-After. Ruff, strict mypy, Actionlint, 73 Python 3.12 offline tests and 12 subtests passed. All three local blobs passed full-hash verification. |
| M6 | Complete | [Morning report](MORNING_REPORT.md) records the eight hosted endpoint results, seven independent checks, credential rotation commands and remaining caveats. The reviewed revision passed [CI](https://github.com/mailshreyanshp/rawvault/actions/runs/50969391241), [R2 ingest and full hash](https://github.com/mailshreyanshp/rawvault/actions/runs/50969457154) and [private compaction](https://github.com/mailshreyanshp/rawvault/actions/runs/50969539980). [Repeat audit](https://github.com/mailshreyanshp/rawvault/actions/runs/50969454402) confirmed seven accessible feeds and the FCC robots restriction. |

The operator asked to provision the empty GitHub repository and R2 bucket during M2. Those resources were created before the code push. The final selected Cloudflare account was the authenticated account other than `personal`. No deployment credentials were installed in this milestone.

## Scheduled ingestion follow-up

- Six-hour polling at 00:17, 06:17, 12:17 and 18:17 UTC covers `ca_grants_offered`, `openfda`, `uk_charity_commission` and `uk_fhrs`. See [schedule controls](docs/RUNBOOK.md#schedule-controls) for probe, backstop and ledger rules.
- Daily polling at 04:43 UTC covers `sba_7a_504` and `sg_acra_col2` through the `monthly` profile.
- Weekly on Sunday at 03:43 UTC has an empty matrix. EPA still requires component-license review. A direct read of FCC's robots policy found only a PiplBot restriction. The scoped hosted crawler received HTTP 403 for `robots.txt` on both cadences, so FCC is disabled for scheduling and remains in the endpoint audit. [Hosted audit](https://github.com/mailshreyanshp/rawvault/actions/runs/50970282007) · [FCC robots policy](https://data.fcc.gov/robots.txt) · [Diagnostic issue](https://github.com/mailshreyanshp/rawvault/issues/1)

## License and timestamp provenance

- The hosted EPA smoke wrote two exact legal documents to private R2 and
  reused both blob keys on its second pass. Three OpenTimestamps calendars
  issued pending receipts for both license manifests and the ledger rollup.
  [Hosted snapshot](https://github.com/mailshreyanshp/rawvault/actions/runs/51031615985)
- Quarterly capture, weekly proof upgrades, and optional Bitcoin
  verification are covered in the [provenance runbook](docs/PROVENANCE.md).
