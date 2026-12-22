#Requires -Version 7.0
param([switch]$Apply)

$repo = 'mailshreyanshp/rawvault'
$checks = [ordered]@{
    ca_grants_offered = '17 */6 * * *'
    openfda = '17 */6 * * *'
    uk_charity_commission = '17 */6 * * *'
    uk_fhrs = '17 */6 * * *'
    sba_7a_504 = '43 4 * * *'
    sg_acra_col2 = '43 4 * * *'
    epa_echo_frs = '43 3 * * 0'
}

if (-not $Apply) {
    foreach ($check in $checks.GetEnumerator()) {
        "HEALTHCHECKS_$($check.Key.ToUpperInvariant())_PING_URL  $($check.Value) UTC"
    }
    return
}

# Keep the management key and returned ping URLs out of output and files.
$existingSecrets = @(gh secret list --repo $repo --json name --jq '.[].name' 2>$null)
if ($LASTEXITCODE) {
    throw 'Could not list repository Actions secrets. Check gh authentication.'
}
$secretKey = Read-Host 'Read/write API key for the dedicated rawvault Healthchecks project' -AsSecureString
$request = @{
    Uri = 'https://healthchecks.io/api/v3/checks/'
    Headers = @{'X-Api-Key' = [System.Net.NetworkCredential]::new('', $secretKey).Password}
    MaximumRedirection = 0
    TimeoutSec = 15
    ErrorAction = 'Stop'
}
try {
    try {
        $inventory = Invoke-RestMethod @request
    } catch {
        throw 'Could not read the Healthchecks project. Verify its read/write API key.'
    }

    foreach ($check in $checks.GetEnumerator()) {
        $feed = $check.Key
        $secret = "HEALTHCHECKS_$($feed.ToUpperInvariant())_PING_URL"
        if ($secret -in $existingSecrets) {
            "$secret is already configured."
            continue
        }
        $slug = "rawvault-$feed"
        $matchesForSlug = @($inventory.checks | Where-Object slug -eq $slug)
        if ($matchesForSlug.Count -gt 1) {
            throw "Multiple Healthchecks checks use $slug. Resolve the duplicate first."
        }
        $remoteCheck = $matchesForSlug | Select-Object -First 1
        if ($remoteCheck) {
            if ($remoteCheck.schedule -ne $check.Value -or $remoteCheck.tz -ne 'UTC' -or $remoteCheck.grace -ne 7200) {
                throw "The existing $slug check differs from the expected UTC cron or grace period."
            }
        } else {
            $body = @{
                name = $feed
                slug = $slug
                tags = 'rawvault'
                schedule = $check.Value
                tz = 'UTC'
                grace = 7200
                methods = 'POST'
                channels = '*'
                unique = @('slug')
            } | ConvertTo-Json -Compress
            try {
                $remoteCheck = Invoke-RestMethod @request -Method Post -ContentType 'application/json' -Body $body
            } catch {
                throw "Could not create Healthchecks check $slug. Check project access and account capacity."
            }
        }
        if ($remoteCheck.ping_url -notmatch '^https://hc-ping\.com/[a-f0-9-]{36}$') {
            throw "Healthchecks did not return a UUID ping URL for $slug."
        }
        $remoteCheck.ping_url | gh secret set $secret --repo $repo 2>$null
        if ($LASTEXITCODE) {
            throw "Could not save $secret. Rerun to reuse the existing check."
        }
        "Configured $secret."
    }
} finally {
    $request.Headers.Clear()
    $secretKey.Dispose()
}
