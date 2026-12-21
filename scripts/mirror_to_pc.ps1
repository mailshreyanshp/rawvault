[CmdletBinding()]
param(
    [ValidatePattern('^[a-zA-Z0-9_][a-zA-Z0-9_.-]*:[a-z0-9][a-z0-9.-]*$')]
    [string]$Remote = 'rawvault:rawvault-prod',

    [string]$Destination = (Join-Path $PSScriptRoot '../data')
)

$ErrorActionPreference = 'Stop'
$localPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath(
    $Destination
)
if (-not [System.IO.Path]::IsPathFullyQualified($localPath)) {
    throw 'Expected a local filesystem destination.'
}

$copyArguments = @(
    'copy', '--immutable', '--checksum',
    '--include', '/blobs/**', '--include', '/ledger/**', '--', $Remote, $localPath
)
& rclone @copyArguments
if ($LASTEXITCODE -ne 0) {
    throw "rclone copy exited with code $LASTEXITCODE."
}
