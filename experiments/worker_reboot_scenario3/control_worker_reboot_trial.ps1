# One-trial baseline or GitOps worker-reboot control: laptop fault step.
#
# Adapted from the successful pilot PowerShell procedure. Prepare and verify
# the seed, writer, observer and trial backup on EC2 before running this file.
# This file requests one reboot and uploads its result. It does not reset,
# start, measure, archive, or repeat a trial. No screenshot code is included.
#
# Formal schedule: backup snapshot completion + 300 seconds. The observer
# measures recovery with its monotonic clock. Preserve failed attempts.
param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^(baseline|gitops)-worker-reboot-1m-(0[1-9]|10)(-attempt[0-9]{2})?$')]
    [string]$TrialId,
    [Parameter(Mandatory = $true)]
    [string]$EvidenceFolder
)
$ErrorActionPreference = 'Stop'
Set-Location 'D:\Thesis\gitops-terraform-kubernetes-dr'
# Fix the backup location and worker identity for this experiment.
$bucket = 'thesis-dr-backups-853377042744-eu-west-1'
$region = 'eu-west-1'
$awsProfile = 'thesis-dr'
$instanceId = 'i-025c4489ba96e9414'

# Check laptop UTC against the AWS S3 server Date header. This is
# independent of the stopped Windows Time service. The HTTP Date has
# one-second precision, refuse a slow response or a large offset.
$clockSamples = @()
for ($i = 0; $i -lt 3; $i++) {
    $before = [datetimeoffset]::UtcNow
    $headers = $null
    try {
        $response = Invoke-WebRequest -Uri 'https://s3.eu-west-1.amazonaws.com/' -Method Head -UseBasicParsing -TimeoutSec 5
        $headers = $response.Headers
    } catch {
        if ($_.Exception.Response) { $headers = $_.Exception.Response.Headers }
    }
    $after = [datetimeoffset]::UtcNow
    if (!$headers -or !$headers['Date']) { throw 'AWS UTC date unavailable; no reboot.' }
    $awsTime = [datetimeoffset]::Parse($headers['Date'])
    $roundTrip = ($after - $before).TotalSeconds
    $midpoint = $before.AddTicks([long](($after - $before).Ticks / 2))
    $clockSamples += [pscustomobject]@{
        sampled_at_utc = $midpoint.ToString('o')
        aws_date_utc = $awsTime.ToString('o')
        round_trip_seconds = $roundTrip
        offset_seconds_approx = ($midpoint - $awsTime).TotalSeconds
    }
}
# Use the quickest response to limit clock uncertainty before scheduling.
$bestClock = $clockSamples | Sort-Object round_trip_seconds | Select-Object -First 1
if ($bestClock.round_trip_seconds -gt 2 -or [math]::Abs($bestClock.offset_seconds_approx) -gt 2) {
    throw 'Laptop UTC offset too uncertain for the five-second fault window; no reboot.'
}

# Download current observer status and verified backup metadata. Keep every
# file under a unique formal attempt folder; never overwrite a failed trial.
if (Test-Path -LiteralPath $EvidenceFolder) { throw 'Evidence folder already exists.' }
New-Item -ItemType Directory -Path $EvidenceFolder | Out-Null
$laptopEvidence = Join-Path $EvidenceFolder 'laptop'
New-Item -ItemType Directory -Path $laptopEvidence | Out-Null
$clockSamples | ConvertTo-Json -Depth 3 | Set-Content -LiteralPath (Join-Path $laptopEvidence 'clock-check.json')
$statusPath = Join-Path $laptopEvidence 'observer-ready.json'
$backupPath = Join-Path $laptopEvidence 'backup-metadata.json'
aws s3api get-object --bucket $bucket --key "backups/observer/$TrialId/control-state.json" --profile $awsProfile --region $region $statusPath | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Observer status unavailable; no reboot.' }
aws s3api get-object --bucket $bucket --key "backups/$TrialId/backup-metadata.json" --profile $awsProfile --region $region $backupPath | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Backup metadata unavailable; no reboot.' }
# Read the current observer state and verified snapshot metadata.
$state = Get-Content -LiteralPath $statusPath -Raw | ConvertFrom-Json
$backup = Get-Content -LiteralPath $backupPath -Raw | ConvertFrom-Json

# Reject stale probes, stopped writer, failed verification or wrong worker.
if ($state.trial_id -ne $TrialId -or !$state.observer_active -or !$state.writer_active -or $state.first_failure -or $state.timing -or $state.last_probe.event -ne 'healthy') {
    throw 'Observer or writer is not ready; no reboot.'
}
foreach ($stamp in @($state.published_at_utc, $state.latest_ack_at, $state.last_probe.finished_at_utc)) {
    $age = ([datetimeoffset]::UtcNow - [datetimeoffset]::Parse($stamp)).TotalSeconds
    if ($age -lt -2 -or $age -gt 20) { throw 'Observer status is stale; no reboot.' }
}
if ($backup.backup_uri -ne "s3://$bucket/backups/$TrialId/records-backup.sqlite3" -or !$backup.sqlite_integrity_verified -or !$backup.s3_download_verified -or !$backup.s3_version_id -or $backup.backup_records -le 1000000 -or $state.ready.backup_sha256 -ne $backup.backup_sha256 -or $state.ready.backup_records -ne $backup.backup_records) {
    throw 'Observer and verified backup do not match; no reboot.'
}
# Confirm that the reboot target is the expected running worker.
$raw = (aws ec2 describe-instances --instance-ids $instanceId --profile $awsProfile --region $region --output json) -join [Environment]::NewLine
if ($LASTEXITCODE -ne 0) { throw 'Worker lookup failed; no reboot.' }
$instance = (ConvertFrom-Json -InputObject $raw).Reservations[0].Instances[0]
if ($instance.State.Name -ne 'running' -or $instance.PrivateIpAddress -ne '172.31.37.253') {
    throw 'Worker identity or IP changed; no reboot.'
}

# The formal fault is 300 seconds after backup snapshot completion not
# 120 seconds after laptop readiness as in the GitOps pilot.
$due = [datetimeoffset]::Parse($backup.snapshot_finished_at_utc).AddSeconds(300)
if (($due - [datetimeoffset]::UtcNow).TotalSeconds -lt 30) {
    throw 'Too little time remains before scheduled fault; no reboot.'
}
# Pass the backup-relative UTC deadline to the one-shot fault scheduler.
$dueText = $due.ToString('o')
Write-Output "Trial: $TrialId"
Write-Output "Scheduled reboot UTC: $dueText"
$faultDir = Join-Path $laptopEvidence 'fault'
python experiments/run_scheduled_step.py --at $dueText --max-lateness 5 --output-dir $faultDir --execute -- aws ec2 reboot-instances --instance-ids $instanceId --profile $awsProfile --region $region --no-cli-pager
$stepExit = $LASTEXITCODE

# Upload the recorded result exactly once, even if the request failed.
$resultPath = Join-Path $faultDir 'result.json'
if (!(Test-Path -LiteralPath $resultPath)) { throw 'Fault result missing; do not retry.' }
aws s3api put-object --bucket $bucket --key "backups/observer/$TrialId/fault-result.json" --body $resultPath --if-none-match '*' --profile $awsProfile --region $region | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Fault result upload failed; preserve local files.' }
if ($stepExit -ne 0) { throw 'Reboot request failed; do not retry this ID.' }
Get-Content -LiteralPath $resultPath
