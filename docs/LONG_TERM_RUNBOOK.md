# Long-term portfolio runbook

## Lightweight overwrite sources

Adaptive probe bounds control collection. Upstream publication times,
local time zones and rigid release dates do not control the poller.
Keep the endpoint discovery and legal provenance evidence in
[Assumptions](ASSUMPTIONS.md). Keep the content-addressed archive, ledger
and provenance private and immutable. Mirror through verified copy only.

| Portfolio area | Scheduled scope | Operator gate |
| --- | --- | --- |
| Texas TABC delinquency | License review hold | Confirm Chapter 552 implications and dataset licensing. Review sole-proprietor owners and addresses before redistribution. |
| FMCSA Motus | CC0 daily insurance and revocation/suspension differences | Keep both legacy All With History full tables disabled. Full daily snapshots project 12.764 GB/year at sampled raw sizes. Reassess rights and the combined size budget before a change. |
| WARN | California EDD XLSX paused after hosted robots HTTP 403 | Require repeat authorized reachability before restoring the schedule. Keep at most three states and disable a state if the workbook repeatedly disappears or the publisher moves to PDF or script-only access. |
| CMS NPPES | Version 2 weekly increment and monthly deactivation | Treat provider identity and contact fields as potentially identifying. The full monthly baseline is outside scope. |
| CMS HPT | First-party CMP list HTML | An external cms-hpt.txt follow-up requires an approved finite hostname list and a separate scoped worker. Leave hospital MRFs outside the collection. |

Explicit exclusions are France's fr_ademe_syderep, Cyprus's cy_drcor,
the FAA ReleasableAircraft.zip download and the approximately
1,084.84 MB NPPES monthly full export.

## Capacity estimate

Using December 22 identity response sizes, one changed Motus delta per
dataset per day, 52 weekly NPPES releases, 12 deactivation ZIPs, and
one changed CMP page per day gives approximately 0.535 GB/year.
Using the CMP 512 KiB cap at that same rate gives approximately
0.655 GB/year, before ledger and provenance overhead. Up to 104
California workbook revisions would add about 0.009 GB/year once
the feed resumes. Re-estimate with several weeks of
actual version counts. File variability, corrections, or more frequent
versions can change the projection. Review projected growth against
the approximately 1 GB/year addition budget.

For storage only, apply the rates to GB above the available 10 GB
allocation. The 2027 R2 Standard rate is $0.0185 per GB-month once the
account's transition date applies. Backblaze B2 pay-as-you-go lists
$6.95 per TB-month. Requests, account-wide usage, object growth and
other billable activity can affect the invoice. [R2 pricing](https://developers.cloudflare.com/r2/pricing/) · [Backblaze pricing](https://www.backblaze.com/cloud-storage/pricing/)
