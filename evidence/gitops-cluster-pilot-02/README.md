# GitOps full-cluster recovery pilot 02

## Purpose

Validate recovery after replacing both Kubernetes EC2 nodes.
Terraform recreated the instances; scripts installed k3s and ArgoCD,
prepared credentials and restored the SQLite backup from S3.
ArgoCD then deployed the application from Git.

An independent EC2 observer measured recovery through the worker's
private address. Worker discovery updated this address automatically.

## Results

- Application contained 661 records before failure.
- The verified backup contained 640 records.
- All 640 backup records were recovered with matching id, client_ref,
  value and stored_at fields.
- Of 40 logged pre-failure acknowledged writes, 19 were recovered
  and 21 were missing.
- No changed or duplicate recovered records were reported.
- A separate post-recovery write succeeded, bringing the count to 641.
  That new write is excluded from the saved recovery comparison.

## Recovery timing

- First failed probe completed: 2026-10-19T22:11:52.668Z
- Server verification completed: 2026-10-19T22:31:01.424063Z
- Observer verification completed: 2026-10-19T22:31:05.500Z
- Observed recovery duration: 1152.832073 seconds (19m 12.832s)

The duration runs from completion of the first failed health probe
to backup-record verification following three successful health probes.
It includes manual rebuilding, installation and credential preparation.

Worker discovery found the replacement worker at
2026-10-19T22:14:15.086673Z. Refreshing the browser terminal did not
interrupt the background measurement.

## Backup coverage and data loss

The snapshot finished at 2026-10-19T22:03:22.616431Z.
It overlapped the end of the first 20-write batch: 19 of those writes
were included, while record 641 was acknowledged after the snapshot.
All 20 writes in the second batch were also outside the backup.

Before failure, comparison with the downloaded backup confirmed
19 logged writes matched and 21 were absent. Recovery reproduced
that backup coverage.

The latest recovered acknowledgement was at
2026-10-19T22:03:22.345Z. Its gap to detected failure was 510.323 seconds.

## Limitations

This was a functional pilot, not a controlled performance comparison.
Writes occurred in two batches; the acknowledgement-based recovery-point
gap includes idle time and is not an exact database-level RPO.

Starting data, backup timing and operator delays differed from the
baseline pilot. The baseline also had a discovery-service interruption.
These pilot results do not establish a GitOps performance advantage
or a difference in data-protection capability.

The measurement checks HTTP health and backup-record reads.
Write capability was tested separately after recovery.

## Evidence

measurement/ contains external probes, timing and record verification.
server/ contains recovery-script verification and the ArgoCD Application.
backup/ contains snapshot metadata, checksum and download information.
CSV files and attempt journals preserve the acknowledged workload.

replacement-requested-at.txt records the laptop's request timestamp,
not the exact instant of node failure.
