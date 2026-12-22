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
| Daily ingest | Every day at 09:17 |
| Weekly ingest | Sunday at 03:43 |
| Monthly ingest | The 2nd at 04:23 |
| Catalog compaction | Every day at 16:11 |
| Endpoint audit | Tuesday at 06:47 |
| Keepalive | The 1st and 15th at 05:29 |

The UTC schedule audit observed FHRS bulk `Last-Modified: Tue, 22 Dec 2026
02:27:51 GMT` and the California bulk object `Last-Modified: Mon, 21 Dec 2026
08:01:25 GMT`. Both snapshots appeared after the old 02:17 start on their
respective dates. The 09:17 slot is 1h15m35s after the later observed clock
time. Recurring publication times still need verification. The 16:11
compaction starts 6h54m after the daily slot, allowing for the current 10-minute
planner and four serial 90-minute ingest jobs plus nominal queue headroom.
Actual workflow starts may be delayed. [FHRS open data](https://ratings.food.gov.uk/open-data) · [California resource metadata](https://publish.data.ca.gov/api/3/action/resource_show?id=111c8c88-21f6-453c-ae2c-b4785a0624f5) · [GitHub schedule behavior](https://docs.github.com/en/actions/how-tos/troubleshoot-workflows)

## Recovery

| Symptom | Action |
| --- | --- |
| Discovery HTTP `403`, blocked robots rules or DNS failure | Review the affected host and current official documentation. Keep the feed disabled for unattended ingestion if access remains restricted. |
| Worker timeout or lock contention | Check whether another run is active and inspect its report. Retry after it exits. |
| Byte-drop quarantine | Inspect the forensic JSON under `data/quarantine/<feed_id>/`. With the upstream change confirmed, run the same feed and cadence with `--force-accept-anomaly`. |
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
frontier state, and provenance index. Every snapshot has a private R2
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
