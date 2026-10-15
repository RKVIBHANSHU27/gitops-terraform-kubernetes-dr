# GitOps full-cluster recovery pilot 01

Date: 2026-10-15
Preparation repository commit: f7a338c4843799d7edd2c80727b459dfcb1a834d

## Purpose
Validate recovery after replacing both EC2 nodes, using Terraform,
k3s, the shared backup-restore procedure and ArgoCD application deployment.

## Results
- Application records before failure: 620.
- Verified backup records: 600.
- Additional writes acknowledged and logged outside the cluster: 20.
- Both EC2 nodes were replaced and Kubernetes rebuilt.
- GitOps recovery completed with exit code 0.
- All 600 backup records were verified by id, client_ref, value and stored_at.
- All 20 post-backup acknowledged writes were missing after recovery.

## Timing evidence
- Observer detected outage: 2026-10-15T18:49:26.091Z.
- Server-side record verification: 2026-10-15T19:18:53.131784Z.
- External observer verified recovery: 2026-10-15T19:48:03.023Z.
- Raw observed recovery duration: 3516.932735 seconds.

The laptop's public IP changed during the trial, causing a mismatch with
the AWS access rule. Laptop access was restored later through another
hotspot and an updated rule. Guided manual work and troubleshooting also
contributed to elapsed time.

Retain the raw timing unchanged. This pilot is excluded from the main
performance comparison. No corrected recovery duration is claimed.

## Recovery-point measurement
The acknowledgement log contains only the 20 post-backup writes.
None survived, so the script could not calculate a surviving-acknowledgement
time gap. Null values do not mean zero RPO.
The record-loss count is verified; a time-based recovery-point comparison
was not established by this pilot.

## Required before the main experiments
- Use a stable observer outside the two-node failure scope.
- Start acknowledgement logging before taking a fresh consistent backup,
  and continue logging after it.
- Record backup recovery-point information and recovery-stage timestamps.
- Use matching measurement settings and procedures for both approaches.
