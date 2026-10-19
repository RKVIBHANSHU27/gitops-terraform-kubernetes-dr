# Baseline full-cluster recovery pilot

## Purpose

Validate recovery after replacing both Kubernetes EC2 nodes, using
Terraform, k3s installation scripts, S3 backup restoration and kubectl
deployment. ArgoCD was not installed on the replacement cluster.

The independent EC2 observer remained outside the node replacement.

## Results

- Application contained 640 records before failure.
- The verified backup contained 620 records.
- All 620 backup records were restored with matching id, client_ref,
  value and stored_at fields.
- Of 40 externally logged pre-failure acknowledged writes, 20 were
  recovered and 20 post-backup writes were missing.
- No changed or duplicate recovered records were reported.
- A separate post-recovery write succeeded, bringing the count to 621.
  This write is excluded from the saved recovery comparison.

## Recovery timing

- First failed probe completed: 2026-10-19T19:50:38.481Z
- Server verification completed: 2026-10-19T20:08:18.555575Z
- Observer verification completed: 2026-10-19T20:11:30.405Z
- Observed recovery duration: 1251.923094 seconds

The observer measured from completion of the first failed health probe
to backup-record verification following three successful health probes.
This includes manual infrastructure and application recovery steps.

The worker-discovery service had stopped before the experiment.
Consequently, the observer continued probing the old worker IP until
the URL was manually refreshed at 2026-10-19T20:11:24.130873Z.
The measured duration includes this delay and has not been adjusted.
It is retained as pilot evidence, not a clean comparative RTO result.

## Recovery-point evidence

The latest recovered logged acknowledgement was at
2026-10-19T15:07:45.653Z. Its gap to detected failure was 16972.828 seconds.

Writes were generated in two short batches, with a long idle period
before failure. This acknowledgement-based gap is not an exact database
RPO and is not used as a controlled comparison result.

The direct data-loss result is 20 missing acknowledged writes.
Backup snapshot timestamps, checksum and S3 version are recorded in
backup/backup-metadata.json.

## Evidence notes

The measurement/ directory contains the completed observer run.
The server/ directory contains the recovery script's local verification.
The measurement-interrupted-before-fault/ directory preserves an earlier
interrupted run that detected no outage; it is excluded from results.

replacement-requested-at.txt uses the laptop clock and records the
request time, not the exact node failure time.

Final comparison trials require continuous logged writes, controlled
backup and failure timing, and verified active worker discovery.
