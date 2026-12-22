# License snapshots and timestamp proofs

Quarterly snapshots run January 3, April 3, July 3, and October 3 at 05:23
UTC. A separate Monday 06:17 UTC workflow upgrades pending proofs. Both
workflows serialize provenance writes and require the existing private
`VAULT_CLOUD_*` R2 configuration and `VAULT_STORAGE_MODE=s3_compat`.

## License snapshots

```sh
uv run rawvault snapshot-licenses --feed openfda --require-cloud
gh workflow run snapshot-licenses.yml -f feed=openfda -f repeat=true
```

Each configured URL has a separate series under `provenance/licenses/`.
The JSON records exact response SHA-256, a normalized visible-text hash,
response metadata, and the content-addressed blob key. Text and PDF use
the raw hash. HTML normalization omits script, style, template contents,
comments, attributes, and whitespace variations. A publisher's enclosing
page can change independently of the legal text. Review reported wording
changes against the original page. A wording change sends one aggregate
Priority 4 ntfy notification, or Pushover high priority when configured.

HTTP 403 and 404 create a failed snapshot and the run continues. Other
network or validation failures are recorded for every affected URL. The
command exits nonzero at the end when any affects an enabled feed without a
license hold. Storage and existing-record integrity failures stop immediately.
A successful fetch after a failed one compares against the last successful
copy. Use `--dry-run` to probe without creating records, stamping, or sending
notifications. `--no-anchor` saves the snapshots for a later license stamp.

The four manifests without a documented governing URL are
`ca_grants_offered`, `sba_7a_504`, `uk_charity_commission`, and
`usda_fsis_mpi`. The requested France, Texas, and Cyprus feeds have no
manifest in this repository. FCC, Denver, and San Francisco use the
publisher catalog pages that record their dataset license declarations.

## Timestamp proofs

```sh
uv run rawvault stamp-timestamps --scope ledger --require-cloud
uv run rawvault stamp-timestamps --scope track_record --file ./private-memo.txt \
  --record-id memo-001 --category underwriting --require-cloud
uv run rawvault upgrade-timestamps --require-cloud
uv run rawvault verify-timestamps --offline
```

Track-record payloads stay local. The manifest stores the content digest,
byte size, category, and declared record ID and time. With
`--digest-sha256`, the digest is supplied directly and the byte size is
unknown. Use generic identifiers and categories. To retry a failed stamp
against the same bytes, use the original `--record-id`. Omitting the ID on
a ledger or license stamp retries an unstamped or failed tail first. The
published manifest filename and every proof revision are immutable.

Scope-specific reservation records prevent two writers extending the same
parent. A subsequent write can recover a reserved unpublished tail from its
stored canonical bytes. Ledger manifests commit to new envelope digests and
associated CAS identities, with a feed count and observation date range.
The first ledger stamp covers the full existing ledger. New license
manifests commit to the current snapshot records and their raw and normalized
digests. A manual license stamp can collect previously unanchored records.

Each successful calendar produces its own `.<calendar-hash>.pending.ots`.
The optional comma-separated `OTS_CALENDAR_URLS` replaces the verified
public defaults. For configured non-default issuers, add exact public
hostnames in the comma-separated `OTS_ALLOWED_HOSTS` variable. Calendar
submissions contain a 32-byte manifest digest. One valid receipt is enough
to mark the manifest pending. If every submission fails, the manifest and
its `stamp_failed` revision stay available for restamping.

Upgrade stores a separate `.confirmed.<revision>.ots` plus its immutable
status revision. `calendar_upgraded` means the proof contains a Bitcoin
block attestation. Set `OTS_VERIFY_ESPLORA_URL` to an approved HTTPS base
URL, such as `https://blockstream.info/api`, and use `--verify-bitcoin` to
check the header independently. The workflow enables verification when the
secret is set. `bitcoin_verified` means the computed proof root agreed with
that service's block header. `verify-timestamps --offline` checks archive
chain continuity, receipt checksums, and proof structure without contacting
calendars or a Bitcoin header service. It uses whichever archive storage
mode is configured. Export a manifest with its confirmed proof and verify
through a Bitcoin full node with the standard OpenTimestamps client if you
need independent buyer-side verification.

OpenTimestamps establishes integrity and existence no later than the
anchoring block's time. Authorship, legal ownership, and claim accuracy
require separate evidence. A pending receipt has yet to establish that
Bitcoin time bound. Chain validation detects missing internal links. Keep
independent copies of anchored manifests and their receipts to detect tail
removal and validate the published archive head.

Both local mirror scripts include both provenance prefixes with immutable
copy. The optional B2 cold mirror also copies license blobs and provenance
objects. Keep mirrors private and set `HEALTHCHECKS_LICENSES_URL` if you
want a quarterly heartbeat.

[Public calendars](https://opentimestamps.org/) ·
[OpenTimestamps package](https://pypi.org/project/opentimestamps/0.5.0/) ·
[Esplora API](https://github.com/Blockstream/esplora/blob/master/API.md)
