# Operator runbook

## Daily review

```sh
uv run rawvault doctor
uv run rawvault status
gh run list --limit 10
gh issue list --state open --search 'rawvault endpoint audit'
```

Read [MORNING_REPORT.md](../MORNING_REPORT.md) for provisioning evidence and
outstanding actions. A feed run writes a JSON report under `data/reports/` on
the machine that ran it and publishes its immutable ledger event after blob
verification. In cloud mode the R2 ledger is authoritative. `status` is a
local projection. Run `rebuild-catalog` to refresh it from R2 first.

## Probe and smoke

```sh
gh workflow run endpoint-audit.yml
gh run list --workflow endpoint-audit.yml --limit 3
gh run watch RUN_ID --exit-status
gh run download RUN_ID --name endpoint-audit --dir audit-evidence
```

The endpoint audit reports discovery from GitHub-hosted runner IPs. Commands
run on the operator host can have different access. A failed discovery
should include an HTTP status when available, safe redirect hosts, and a
diagnostic. Resolve an upstream access restriction with the publisher.

```sh
uv run rawvault check-connections --format json
uv run rawvault run --feed openfda --only-resource drug/shortages --max-bytes 16777216
uv run rawvault verify-vault --full-hash
```

Verify that the full-hash output shows a positive count when checking a smoke
download. Zero checked objects is an empty-vault result.

## Schedule controls

After checking the source caveats, hosted audit and cloud smoke, enable
automated ingestion and catalog compaction with the repository variable.

```sh
gh variable set RAWVAULT_SCHEDULES_ENABLED --body true
```

To pause scheduled ingestion, set it to `false`. Use explicit manual smoke
runs during remediation. The default branch supplies schedule definitions
and trusted execution code. Public repositories can lose scheduled workflow
activation after 60 days of inactivity. Keepalive commits track repository
activity and only update `state/heartbeat.json`. [GitHub schedule behavior](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)

| Workflow | UTC schedule |
| --- | --- |
| Adaptive feed poller | Every day at 00:17, 06:17, 12:17 and 18:17 |
| Catalog compaction | Every day at 16:11 |
| Endpoint audit | Tuesday at 06:47 |
| Keepalive | The 1st and 15th at 05:29 |

Each tick reads the private ledger and dispatches only feeds whose probe
deadline has arrived. `uv run rawvault due-feeds --format json` displays
the current plan. `--now` accepts a timezone-aware ISO timestamp and
`--include-disabled` includes due but excluded rows for inspection. A
manual poller dispatch can limit its plan to one feed. The worker rechecks
the deadline before probing to handle intervening runs.

An unchanged poll multiplies the current interval by the feed's backoff
factor and rounds up to a whole hour, capped at the maximum. A content change
or new publisher revision resets the interval to the minimum. The first
failure retries at the minimum and
consecutive failures increase the interval to the same cap. A provider
`Retry-After` can postpone the probe further. A six-hour tick may run after
the computed deadline.

California compares the CKAN resource timestamp and URL. SBA compares its
resource title
vintage and URL. Singapore compares all 27 child timestamps and locators in
one collection response. FDA compares partition export dates and bulk HEAD
validators. FHRS and Charity Commission compare bulk HEAD validators after
discovery. Content length alone never suppresses a fetch. Compaction reads
committed immutable events and can safely run while another poll is in flight.
Actual workflow starts may be delayed. [GitHub schedule behavior](https://docs.github.com/en/actions/how-tos/troubleshoot-workflows)

`backstop_full_fetch_hours` measures time since the last successful full
fetch and hash. California uses 24 hours, FDA and Charity Commission use 168,
and heavier FHRS, SBA, and Singapore payloads use their publisher signals
without a forced periodic fetch. The first due probe after the backstop
expires bypasses validators and hashes
the body. Matching bytes refresh the full-fetch time without a blob write.
Use `rawvault run --feed FEED --force-full-fetch` for a deliberate recheck.

Every full probe appends a compact checkpoint. Routine unchanged probes
include at most one unchanged observation per resource per UTC day. Later
same-day checks can advance the next deadline with an empty observation
array. Resource-filtered manual runs leave the full-feed deadline alone.
Legacy events replay with the configured minimum as their first interval.
`status` reports feed-level check, success and content-change times alongside
resource validation state. `change_warn_hours` controls informational lag.
Probe failures and quarantine use the urgent notification path.

## Recovery

| Symptom | Action |
| --- | --- |
| Discovery HTTP `403`, blocked robots rules or DNS failure | Review the affected host and current official documentation. Keep the feed disabled for unattended ingestion if access remains restricted. |
| Worker timeout or lock contention | Check whether another run is active and inspect its report. Retry after it exits. |
| Byte-drop quarantine | Inspect the forensic JSON under `data/quarantine/<feed_id>/`. After confirming the upstream change, run the same feed with `--force-accept-anomaly`. |
| Missing or corrupt catalog | Move the closed catalog and any WAL sidecars to private incident storage. Run `uv run rawvault rebuild-catalog` from the durable ledger. |
| Missing or corrupted blob | Preserve the object and its ledger evidence. Restore a proven archive copy into a separate recovery vault and verify with `--full-hash`. |
| R2 credentials unavailable | Keep `VAULT_STORAGE_MODE=local` in the operator shell. Preserve local ledger and blobs for `sync-cloud` after token setup. |
| Cloud ledger has unpublished local events | Migrate the local vault with `uv run rawvault sync-cloud`, or use a separate project checkout and vault for cloud mode. |
| Staging or quarantine space pressure | Review age against `staging_retention_hours` and `quarantine_retention_hours`. These are operator review thresholds. Keep forensic evidence until reviewed. |

Keep each feed on one writer at a time across workstation and hosted
ingestion. The local lock coordinates one vault directory and Actions
concurrency coordinates hosted jobs. Pause that feed's scheduled execution
before ingesting it manually from another machine against the same bucket.

Catalog compaction materializes the SQLite database, per-feed manifests,
resource frontier, feed probe state and provenance index. Every snapshot has
a private R2
`derived/catalog/<sha256>/` prefix. Treat its `_complete.json` marker as the
publication point. Rebuild from archived ledger events if the marker is
missing or unreadable.

## Mirror to the operator host

Configure a private R2 `rclone` remote named `rawvault` with a bucket-scoped
read-only key. The scripts copy `blobs/` and `ledger/` into a local vault.
Use `.env.example` as a variable reference and supply secret values through
your shell or secret manager.

```powershell
./scripts/mirror_to_pc.ps1 -Remote rawvault:rawvault-prod -Destination ./data
$env:VAULT_STORAGE_MODE = 'local'
uv run rawvault rebuild-catalog
uv run rawvault verify-vault --full-hash
```

```sh
bash scripts/mirror_to_pc.sh rawvault:rawvault-prod ./data
VAULT_STORAGE_MODE=local uv run rawvault rebuild-catalog
VAULT_STORAGE_MODE=local uv run rawvault verify-vault --full-hash
```

The verified native alternative is `uv run rawvault mirror-local` with
primary credentials in the shell. The archived payloads and projections
belong in private storage. [rclone copy semantics](https://rclone.org/commands/rclone_copy/)

If hosted runner access differs from authorized access on an operator host,
run the same scoped client periodically on that permitted host and record
its origin. A private VPS can serve the same role if the endpoint allows it.
