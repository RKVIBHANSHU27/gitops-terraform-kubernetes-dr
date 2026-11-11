# Run from Windows PowerShell. Preview is the default; -Execute requests one replacement.
# This laptop role checks readiness, schedules the fault, and retains Terraform evidence.
param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^(baseline|gitops)-full-cluster-(100k|1m)-(0[1-5]|pilot-[0-9]{2})(-attempt[0-9]{2})?$')]
    [string]$TrialId,
    [Parameter(Mandatory = $true)] [string]$EvidenceFolder,
    [switch]$Execute
)
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
Set-Location $repo
$bucket = 'thesis-dr-backups-853377042744-eu-west-1'
$profileName = 'thesis-dr'
$region = 'eu-west-1'
# Preview never contacts AWS or changes Terraform state.
if (!$Execute) {
    Write-Output "PREVIEW: $TrialId; check UTC, observer, backup and exact two-node Terraform plan."
    Write-Output 'Schedule one Terraform apply 300 seconds after verified snapshot completion.'
    return
}
if (Test-Path -LiteralPath $EvidenceFolder) { throw 'Evidence folder exists; use another attempt ID.' }
# Keep one unique laptop folder so an interrupted attempt is never overwritten.
New-Item -ItemType Directory -Path $EvidenceFolder | Out-Null
$laptop = Join-Path $EvidenceFolder 'laptop'
New-Item -ItemType Directory -Path $laptop | Out-Null

# One clock check with bounds that match the five-second lateness window.
$beforeClock = [datetimeoffset]::UtcNow
try { $response = Invoke-WebRequest -Uri 'https://s3.eu-west-1.amazonaws.com/' -Method Head -UseBasicParsing -TimeoutSec 5 }
catch { if (!$_.Exception.Response) { throw }; $response = $_.Exception.Response }
$afterClock = [datetimeoffset]::UtcNow
$remoteDate = [datetimeoffset]::Parse([string]$response.Headers['Date'])
$midpoint = $beforeClock.AddTicks([long](($afterClock - $beforeClock).Ticks / 2))
$clock = [pscustomobject]@{
    sampled_at_utc = $midpoint.ToString('o'); aws_date_utc = $remoteDate.ToString('o')
    round_trip_seconds = ($afterClock - $beforeClock).TotalSeconds
    offset_seconds_approx = ($midpoint - $remoteDate).TotalSeconds
}
$clock | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $laptop 'clock-check.json')
if ($clock.round_trip_seconds -gt 2 -or [math]::Abs($clock.offset_seconds_approx) -gt 2) { throw 'Laptop clock uncertainty too large.' }

# Read the independent observer, versioned backup, and old-server archive marker.
$statusPath = Join-Path $laptop 'observer-ready.json'
$backupPath = Join-Path $laptop 'backup-metadata.json'
aws s3api get-object --bucket $bucket --key "backups/observer/$TrialId/control-state.json" --profile $profileName --region $region $statusPath | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Observer status unavailable.' }
aws s3api get-object --bucket $bucket --key "backups/$TrialId/backup-metadata.json" --profile $profileName --region $region $backupPath | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Backup metadata unavailable.' }
$state = Get-Content $statusPath -Raw | ConvertFrom-Json
$backup = Get-Content $backupPath -Raw | ConvertFrom-Json
$archiveMarker = Join-Path $laptop 'server-archive-ready.json'
aws s3api get-object --bucket $bucket --key "backups/observer/$TrialId/automation/server-archive-ready.json" --profile $profileName --region $region $archiveMarker | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Old server evidence archive has not completed.' }
$marker = Get-Content $archiveMarker -Raw | ConvertFrom-Json
if ($marker.trial_id -ne $TrialId -or $marker.phase -ne 'server-archive-ready') { throw 'Wrong archive marker.' }
$seed = if ($TrialId -match '-100k-') { 100000 } else { 1000000 }
# Refuse a stopped writer, stale healthy probe, or mismatched backup.
if ($state.trial_id -ne $TrialId -or !$state.observer_active -or !$state.writer_active -or !$state.ready -or $state.first_failure -or $state.timing -or $state.last_probe.event -ne 'healthy') { throw 'Observer or writer not ready.' }
foreach ($stamp in @($state.published_at_utc, $state.latest_ack_at, $state.last_probe.finished_at_utc)) {
    $age = ([datetimeoffset]::UtcNow - [datetimeoffset]::Parse($stamp)).TotalSeconds
    if ($age -lt -2 -or $age -gt 20) { throw 'Observer state or acknowledgement is stale.' }
}
if ($backup.backup_uri -ne "s3://$bucket/backups/$TrialId/records-backup.sqlite3" -or !$backup.sqlite_integrity_verified -or !$backup.s3_download_verified -or !$backup.s3_version_id -or $backup.backup_records -le $seed -or $backup.backup_sha256 -ne $state.ready.backup_sha256 -or $backup.backup_records -ne $state.ready.backup_records) { throw 'Backup and observer readiness disagree.' }

# Save the current node IDs and build a replacement plan without applying it.
$beforePath = Join-Path $laptop 'terraform-before.json'
& terraform -chdir=terraform output -json | Set-Content -LiteralPath $beforePath
if ($LASTEXITCODE -ne 0) { throw 'Terraform output failed.' }
$before = Get-Content $beforePath -Raw | ConvertFrom-Json
foreach ($name in @('instance_id','worker_instance_id','observer_instance_id')) {
    if (!$before.$name.value) { throw "Terraform output $name missing." }
}
$planPath = Join-Path $laptop 'replacement.tfplan'
$planArgs = @(
    '-chdir=terraform',
    'plan',
    '-input=false',
    '-replace=aws_instance.server',
    '-replace=aws_instance.worker',
    "-out=$planPath",
    '-no-color'
)
& terraform @planArgs
if ($LASTEXITCODE -ne 0) { throw 'Terraform plan failed.' }
$planJsonPath = Join-Path $laptop 'replacement-plan.private.json'
& terraform -chdir=terraform show -json $planPath | Set-Content -LiteralPath $planJsonPath
if ($LASTEXITCODE -ne 0) { throw 'Terraform plan inspection failed.' }
$plan = Get-Content $planJsonPath -Raw | ConvertFrom-Json
# The plan must replace only the server and worker; the observer stays alive.
$changing = @($plan.resource_changes | Where-Object { ($_.change.actions -join ',') -ne 'no-op' })
$addresses = @($changing | ForEach-Object { $_.address } | Sort-Object)
if ($changing.Count -ne 2 -or ($addresses -join ',') -ne 'aws_instance.server,aws_instance.worker' -or
    @($changing | Where-Object { ($_.change.actions -join ',') -ne 'delete,create' }).Count -ne 0) {
    throw 'Plan changes anything other than replacing server and worker; no fault.'
}
$summary = [pscustomobject]@{ trial_id=$TrialId; addresses=$addresses; actions='delete,create'; observer_instance_id=$before.observer_instance_id.value; checked_at_utc=[datetimeoffset]::UtcNow.ToString('o') }
$summary | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $laptop 'plan-summary.json')
# Terraform plan JSON and binary may include secrets; retain privately, never in Git or trial S3.
# Request Terraform apply exactly 300 seconds after the snapshot completes.
$due = [datetimeoffset]::Parse($backup.snapshot_finished_at_utc).AddSeconds(300)
if (($due - [datetimeoffset]::UtcNow).TotalSeconds -lt 45) { throw 'Not enough time to launch scheduled replacement.' }
$faultDir = Join-Path $laptop 'fault'
python experiments/run_scheduled_step.py --at $($due.ToString('o')) --max-lateness 5 --output-dir $faultDir --execute -- terraform -chdir=terraform apply -input=false $planPath
$stepExit = $LASTEXITCODE
$resultPath = Join-Path $faultDir 'result.json'
if (!(Test-Path $resultPath)) { throw 'Scheduled step result missing; preserve attempt.' }
aws s3api put-object --bucket $bucket --key "backups/observer/$TrialId/fault-result.json" --body $resultPath --if-none-match '*' --profile $profileName --region $region | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Fault result upload failed.' }
if ($stepExit -ne 0) { throw 'Terraform replacement failed; preserve evidence, do not retry this ID.' }
# Compare instance IDs after apply and keep the observer identity unchanged.
& terraform -chdir=terraform output -json | Set-Content -LiteralPath (Join-Path $laptop 'terraform-after.json')
if ($LASTEXITCODE -ne 0) { throw 'Post-replacement Terraform output failed.' }
$after = Get-Content (Join-Path $laptop 'terraform-after.json') -Raw | ConvertFrom-Json
if ($after.instance_id.value -eq $before.instance_id.value -or $after.worker_instance_id.value -eq $before.worker_instance_id.value -or $after.observer_instance_id.value -ne $before.observer_instance_id.value) { throw 'Node replacement or observer preservation not verified.' }
Write-Output "PASS: server and worker replaced; observer preserved. Trial $TrialId needs bootstrap and archive."
