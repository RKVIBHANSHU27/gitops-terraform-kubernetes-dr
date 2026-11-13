# Wait for the existing server and observer coordinators, then request one fault.
# Run this once from the Windows checkout after launching both host roles.
param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^(baseline|gitops)-full-cluster-(100k|1m)-(0[1-5]|pilot-[0-9]{2})(-attempt[0-9]{2})?$')]
    [string]$TrialId,
    [Parameter(Mandatory = $true)] [string]$EvidenceFolder,
    [int]$WaitMinutes = 30,
    [switch]$Execute
)
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
Set-Location $repo
if (!$Execute) {
    Write-Output "PREVIEW: wait for $TrialId readiness, then run the existing laptop controller once."
    return
}
if (Test-Path -LiteralPath $EvidenceFolder) { throw 'Evidence folder already exists; use a fresh trial ID.' }
$bucket = 'thesis-dr-backups-853377042744-eu-west-1'
$tmp = Join-Path ([IO.Path]::GetTempPath()) ("scenario4-wait-" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tmp | Out-Null
try {
    $deadline = [datetimeoffset]::UtcNow.AddMinutes($WaitMinutes)
    while ([datetimeoffset]::UtcNow -lt $deadline) {
        $statePath = Join-Path $tmp 'observer.json'
        $backupPath = Join-Path $tmp 'backup.json'
        $markerPath = Join-Path $tmp 'archive.json'
        Remove-Item -LiteralPath $statePath,$backupPath,$markerPath -ErrorAction SilentlyContinue
        $hasState = $false
        try {
            & aws s3api get-object --bucket $bucket --key "backups/observer/$TrialId/control-state.json" --profile thesis-dr --region eu-west-1 $statePath 2>$null | Out-Null
            $hasState = $LASTEXITCODE -eq 0
        } catch { $hasState = $false }
        if ($hasState) {
            $state = Get-Content -LiteralPath $statePath -Raw | ConvertFrom-Json
            if ($state.first_failure -or $state.timing) { throw 'Observer recorded a failure or completed; preserve this attempt.' }
            if ($state.ready -and $state.writer_active -and $state.observer_active -and $state.last_probe.event -eq 'healthy') {
                $hasBackup = $false
                $hasMarker = $false
                try {
                    & aws s3api get-object --bucket $bucket --key "backups/$TrialId/backup-metadata.json" --profile thesis-dr --region eu-west-1 $backupPath 2>$null | Out-Null
                    $hasBackup = $LASTEXITCODE -eq 0
                } catch { $hasBackup = $false }
                try {
                    & aws s3api get-object --bucket $bucket --key "backups/observer/$TrialId/automation/server-archive-ready.json" --profile thesis-dr --region eu-west-1 $markerPath 2>$null | Out-Null
                    $hasMarker = $LASTEXITCODE -eq 0
                } catch { $hasMarker = $false }
                if ($hasBackup -and $hasMarker) {
                    $backup = Get-Content -LiteralPath $backupPath -Raw | ConvertFrom-Json
                    $due = [datetimeoffset]::Parse($backup.snapshot_finished_at_utc).AddSeconds(300)
                    if (($due - [datetimeoffset]::UtcNow).TotalSeconds -le 120) {
                        throw 'Fault deadline is too close for a safe Terraform plan; preserve this attempt.'
                    }
                    Write-Output 'Observer, backup, and archive are ready; running the existing laptop gate.'
                    & (Join-Path $PSScriptRoot 'control_full_cluster_trial.ps1') -TrialId $TrialId -EvidenceFolder $EvidenceFolder -Execute
                    if ($LASTEXITCODE -ne 0) { throw 'Laptop controller failed; preserve this attempt.' }
                    return
                }
            }
        }
        Start-Sleep -Seconds 2
    }
    throw 'Readiness timed out without a fault; preserve this attempt.'
} finally {
    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
}
