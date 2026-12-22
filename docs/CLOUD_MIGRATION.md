# Cloud migration

## R2 primary

1. In the Cloudflare dashboard, open **R2 object storage** and select
   `rawvault-prod`. Create this private bucket only if the dedicated name is
   available. Keep public development URLs and custom domains disabled.
2. Open **R2 object storage → Account Details → API Tokens → Manage**.
   Choose **Create Account API token**, choose **Object Read & Write**, and
   scope it to `rawvault-prod`. A user token can work for a single operator.
3. Save the displayed **Access Key ID**, **Secret Access Key** and S3 service
   endpoint in the approved secret store. Use the jurisdiction-specific
   endpoint shown for the bucket. The usual endpoint is
   `https://<ACCOUNT_ID>.r2.cloudflarestorage.com`.

[Cloudflare R2 authentication](https://developers.cloudflare.com/r2/api/tokens/)

Run from the dedicated GitHub repository. `gh secret set` prompts for input.

```sh
gh secret set VAULT_CLOUD_ACCESS_KEY_ID
gh secret set VAULT_CLOUD_SECRET_ACCESS_KEY
gh secret set VAULT_CLOUD_ENDPOINT
gh variable set VAULT_CLOUD_BUCKET --body rawvault-prod
gh variable set VAULT_CLOUD_REGION --body auto
gh variable set VAULT_STORAGE_MODE --body s3_compat
gh workflow run ingest-feed.yml -f feed=ca_grants_offered -f cadence=daily -f verify_full_hash=true
gh run list --workflow ingest-feed.yml --limit 3
```

Watch the smoke run with `gh run watch RUN_ID --exit-status`. Review ingest
counts and full-hash evidence, then dispatch `gh workflow run
compact-catalog.yml`. To migrate a local vault, supply the same primary
variables through your local secret manager and run `uv run rawvault
sync-cloud`. This publishes verified primary blobs before their event ledger.
Use `uv run rawvault verify-vault --full-hash` with cloud mode enabled to
check every recorded object against the ledger.

## AWS S3 permissions

Use a dedicated private bucket with Block Public Access, encryption and
an explicit principal. Set `VAULT_STORAGE_MODE=s3_compat`,
`VAULT_CLOUD_BUCKET`, and `VAULT_CLOUD_REGION`. Leave
`VAULT_CLOUD_ENDPOINT` empty for standard AWS endpoints outside Actions.
Use the access key and secret variables above. Supply
`VAULT_CLOUD_SESSION_TOKEN` locally if the credentials are temporary.

This write-only identity policy grants object publication in the archive
prefixes. Replace `YOUR-RAWVAULT-BUCKET` with the dedicated bucket name.

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Action": "s3:PutObject",
    "Resource": [
      "arn:aws:s3:::YOUR-RAWVAULT-BUCKET/blobs/*",
      "arn:aws:s3:::YOUR-RAWVAULT-BUCKET/ledger/*",
      "arn:aws:s3:::YOUR-RAWVAULT-BUCKET/derived/catalog/*"
    ]
  }]
}
```

Attach the complementary read permission to the rawvault execution identity.
It retrieves the ledger and verifies uploaded bytes before advancing.

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Action": "s3:ListBucket",
    "Resource": "arn:aws:s3:::YOUR-RAWVAULT-BUCKET"
  }, {
    "Effect": "Allow",
    "Action": "s3:GetObject",
    "Resource": [
      "arn:aws:s3:::YOUR-RAWVAULT-BUCKET/blobs/*",
      "arn:aws:s3:::YOUR-RAWVAULT-BUCKET/ledger/*",
      "arn:aws:s3:::YOUR-RAWVAULT-BUCKET/derived/catalog/*"
    ]
  }]
}
```

The dedicated bucket grants bucket-scoped `ListBucket` so AWS can report an
absent object as HTTP 404 during a preflight HEAD. Object reads and writes
remain scoped to the archive prefixes. [AWS HeadObject permissions](https://docs.aws.amazon.com/AmazonS3/latest/API/API_HeadObject.html)

Add a bucket policy requiring `If-None-Match` on object creation for the
archive writer, including multipart completion. Exempt intermediate part
operations using AWS's `s3:ObjectCreationOperation` condition. A dedicated
incomplete-multipart expiration rule can reclaim failed upload parts.
[AWS conditional-write policy examples](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes-enforce.html)

## Backblaze B2 cold mirror

Create a private mirror bucket and a bucket-scoped app key with `listFiles`,
`readFiles`, and `writeFiles` as needed, omitting `deleteFiles`. Keep the
primary and cold mirror credentials distinct. Use the S3 endpoint and region
shown for the mirror bucket. [Backblaze application keys](https://www.backblaze.com/docs/cloud-storage-application-keys)

Backblaze's public `Put Object` reference does not establish conditional
create semantics for single or multipart writes. Verify both before enabling
the mirror. Use a dedicated disposable test bucket for capability checks and
leave the mirror variables unset if the provider does not enforce both
conditions. [Backblaze S3 Put Object reference](https://www.backblaze.com/apidocs/s3-put-object)

```sh
gh secret set VAULT_MIRROR_ACCESS_KEY_ID
gh secret set VAULT_MIRROR_SECRET_ACCESS_KEY
gh secret set VAULT_MIRROR_ENDPOINT
gh variable set VAULT_MIRROR_REGION --body YOUR_MIRROR_REGION
gh variable set VAULT_MIRROR_CONDITIONAL_PUT_VERIFIED --body 1
gh variable set VAULT_MIRROR_BUCKET --body YOUR_PRIVATE_MIRROR_BUCKET
```

With equivalent local environment values, `uv run rawvault sync-cloud
--cold-mirror` checks mirror bytes before writing receipts and replicates the
ledger after the mirror has the blobs.

## Optional check-ins and Singapore access

A production data.gov.sg key can be stored with `gh secret set SG_API_KEY`.
The legacy `DATA_GOV_SG_API_KEY` Actions secret is still accepted. Local runs
read `DATA_GOV_SG_API_KEY` from the environment. Rotate the key before the
publisher's expiry. The feed can run keyless. Store a full
`https://hc-ping.com/...` check URL with
`gh secret set HEALTHCHECKS_PING_URL`. Use a per-feed override such as
`gh secret set HEALTHCHECKS_CA_GRANTS_OFFERED_PING_URL` for calendars and
failure alerts specific to that feed. With the Hobbyist plan, keep the total
at or below 20 checks. [Healthchecks pricing](https://healthchecks.io/pricing/)
