# Scenario 4: full-cluster replacement protocol (draft for pilot review)

`prepare_full_cluster_seed.py` is a one-time dataset tool: it derives the
100k SQLite candidate and verifies the exact S3 seed version. By contrast,
`prepare_full_cluster_trial.py` creates fresh per-trial metadata and helper
scripts on each host. Scenarios 1–3 used the already frozen 1m seed, so they
did not need a separate seed-building tool.

`scripts/reset_full_cluster_dataset.sh` performs the per-trial 100k/1m reset.
It lives beside the existing `scripts/reset-service-dataset.sh`, while the
scenario 4 coordinator calls it from `experiments/full_cluster_scenario4`.
The two reset scripts share validation and restore steps; this pilot keeps
the tested 1m workflow for scenarios 1–3 unchanged.

The predecessor workflow files are `prepare_service_trial.py`,
`prepare_deployment_trial.py` and `prepare_worker_reboot_trial.py`. Each
prepares one attempt; the scenario 4 equivalent is `prepare_full_cluster_trial.py`.
The older draft's `prepare_seed.py` and this package's
`prepare_full_cluster_seed.py` must not coexist. Keep only the descriptive
name from this package. Build the 100k seed once, then reuse its frozen
manifest across both approaches' 100k attempts. The existing pinned 1m seed
does not need rebuilding. `register` additionally requires the JSON receipt
from downloading the exact S3 object version.

The shared `scripts/restore-data.sh` reads the current object at its S3 key
and checks its SHA-256 before restoring it. Keep each selected seed key
unchanged during the pilots and formal runs; an unexpected new version would
stop restoration rather than silently accept different records. The same
checksum gate applies to the trial backup during post-replacement recovery.

Run the offline checks before a pilot with
`python3 -m unittest discover -s experiments/full_cluster_scenario4/tests -v`.
These tests use synthetic data and do not contact AWS or Kubernetes. They
cannot establish that the Windows Terraform controller or the live bootstrap
works; the matched pilots are still required.

The `complete_full_cluster_trial.py step` action previews by default and
requires `--execute` to run any recovery command. The finalizer requires the
saved two-node plan and two Ready replacement nodes, in addition to timing,
data, and configuration evidence. No production or formal result is implied
by passing the offline tests.

This is a **pilot-stage controller**. The existing `scripts/recover-baseline.sh`
and `recover-gitops.sh` start only after a replacement k3s server and worker
are installed. The staged coordinator, Terraform gate, bootstrap runbook,
configuration capture and finalizer need matched on-AWS pilots before formal
IDs are used. See `PILOT_RUNBOOK.md`.

## Comparison

| Factor | Baseline | GitOps |
| --- | --- | --- |
| Terraform | Same pinned AWS resources; replace server and worker only | Same |
| Observer | Independent EC2, not replaced | Same |
| Writer and snapshot | Same external writer, 1 s pause after completed attempts; verified SQLite S3 snapshot 60 s after writer start | Same |
| Fault | Laptop requests Terraform replacement 300 s after snapshot completion; timestamp and AWS resource actions saved | Same |
| New cluster | Same pinned k3s version, installation order, worker-join procedure, image and credentials | Same |
| Data | Restore the exact trial backup into a fresh PVC and verify SHA-256/integrity | Same |
| App deployment | `recover-baseline.sh` applies the pinned Kubernetes manifest | `recover-gitops.sh` installs/uses pinned Argo CD, creates the pinned Application and waits for sync/health |
| Post-recovery | Same record verifier, configuration check and separate write/read | Same |

Formal matrix: five trials per approach at each of two immutable starting
sizes (100,000 and 1,000,000), for 20 trials total. Use a new attempt ID for
every failed or interrupted attempt. Keep the original attempt, including
its writer journal and Terraform output. The earlier 600-record cluster
pilots are functional evidence only.

## Measurement definitions

* **Observed RTO:** independent observer monotonic interval from completion of
  the first failed HTTP health probe to verification of every backup record
  after three consecutive healthy probes. Also report fault request to first
  healthy HTTP and fault request to verified recovery as distinct timings.
* **Observed acknowledged-write loss:** run `experiments/compare.py` against
  the frozen external acknowledgement CSV and saved recovered records, with
  `--failure-at` set to the actual Terraform replacement command request
  timestamp. Report `acknowledged_before_failure`, `verified_pre_failure_records`,
  `missing_records`, changed/duplicate references and trailing-versus-hole
  classification. Examine the attempt journal for uncertain writes separately.
* **Recovery-point time gap:** report the difference between the fault request
  timestamp and the last surviving acknowledged write
  (`latest_verified_ack_gap_seconds`). Also report
  `verified_prefix_ack_gap_seconds` if there are holes. A positive gap with
  zero missing writes is not proof of data loss; a null gap is not zero. This
  acknowledgement-based gap is an estimate, not an exact database commit RPO.
* **Backup age:** record snapshot start/end and the versioned S3 object. Keep
  it separate from the observed acknowledgement-based recovery-point gap.
* **Success and efficiency:** verify backup checksum/SQLite integrity, all
  backup records, application configuration, one separate post-recovery
  write/read, Argo CD sync/health (GitOps), and timestamped manual steps and
  anomalies. Report failures as outcomes rather than silently discarding them.

## Gates before any formal fault

1. The dataset reset verifies exactly the selected seed size, SHA-256 and
   pinned application revision. The 100k seed must be derived once from the
   pinned 1m seed, uploaded under a unique S3 key and independently downloaded
   and verified. The current 1,000,401-record database is a pilot input only.
2. Both hosts identify the same trial ID, seed, code revision and role; laptop
   and observer clocks are checked. Server/worker are Ready, application
   responds, and the independent worker-discovery service is active.
3. No trial evidence path or S3 prefix already exists. Recovery credentials
   are available outside the two nodes being replaced and are never archived
   in Git or in trial evidence.
4. Writer start is durably logged before backup scheduling; the S3 backup is
   checksum/integrity/version verified; the observer independently verifies
   initial records and publishes readiness. Fault scheduling checks a recent
   healthy probe, a live writer and exact instance IDs.
5. The saved Terraform plan shows **only** server and worker replacement; the
   observer and backup bucket remain. The plan and apply outputs are archived.
6. A matched baseline/GitOps pilot completes recovery, loss comparison,
   configuration verification, post-recovery write/read and evidence export.

## Recovery and finalization

After the fault, record EC2 replacement completion; install pinned k3s on the
fresh server, transfer the *new* join token securely to the fresh worker, wait
for both nodes Ready, install/prepare the same prerequisites, then run the
approach-specific existing recovery script. The observer continues throughout
and follows the new worker IP. Record the UTC start/end and command outcome of
every operator action. Do not reuse the old cluster's token.

Stop the writer after the independent observer finishes and ensure one
`run_end` in the attempt journal. Run `compare.py` using the actual fault
request time and the observer's archived recovered records. Collect the
configuration, Argo CD state (GitOps), post-recovery write/read, logs,
Terraform outputs, and monitoring window. Keep large SQLite and recovered
records outside Git and preserve byte-identical small evidence and full
archive summaries. Do not classify an attempt as formal success before the
finalizer checks all required evidence.

The weekly plan requires RTO **and** RPO (missing acknowledged writes and a
recovery-point time gap), recovery success, configuration consistency, manual
effort, anomalies and retained failed attempts. Dataset freeze follows
validation of all planned formal trials, not merely completion of faults.
