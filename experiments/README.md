# Disaster Recovery Experiments

This directory contains the scripts used to prepare, run and verify
baseline and GitOps-assisted recovery trials.

## Scenarios

| Directory | Failure scenario | Starting records | Trials per approach |
| --- | --- | ---: | ---: |
| `service_selector_scenario1/` | Service-selector fault | 1,000,000 | 10 |
| `deployment_deletion_scenario2/` | Deployment deletion | 1,000,000 | 10 |
| `worker_reboot_scenario3/` | Worker reboot | 1,000,000 | 10 |
| `full_cluster_scenario4/` | Server and worker replacement | 100,000 and 1,000,000 | 5 per dataset |

The final selection contains 80 formal trials: 40 baseline and
40 GitOps-assisted. Pilots, rehearsals and excluded attempts are
recorded separately.

## Shared scripts

| Script | Purpose |
| --- | --- |
| `generate_records.py` | Generate synthetic records |
| `write_load.py` | Send writes and log acknowledgements and request outcomes |
| `measure_recovery.py` | Observe availability and verify recovery |
| `compare.py` | Compare acknowledged writes with recovered records |
| `verify_backup.py` | Verify backup records |
| `verify_configuration.py` | Compare application configuration with the expected state |
| `export_monitoring.py` | Export supporting monitoring evidence |
| `update_app_url.py` | Update the application endpoint |
| `run_scheduled_step.py` | Execute a scheduled experiment step |

## Workflow

1. Prepare and verify the scenarios starting dataset and configuration.
2. Start the external observer and write workload.
3. Take the scheduled backup and introduce the defined fault.
4. Execute the baseline or GitOps-assisted recovery procedure.
5. Finalise the trial and retain its measurements and verification outputs.

Use each scenarios preparation, automation, control and finalisation
scripts. Inspect their command-line arguments before execution.
Full-cluster pilot guidance is in
[`full_cluster_scenario4/PILOT_RUNBOOK.md`](full_cluster_scenario4/PILOT_RUNBOOK.md).

## Measurement notes

Recovery timing follows the scenarios defined measurement boundaries.
HTTP health alone does not establish complete recovery.

Recovery-point gaps use client acknowledgement timestamps rather than
exact database commit times. Interpret them alongside missing-record and
integrity checks. Unacknowledged requests have uncertain commit outcomes.

## Evidence and results

Trial evidence is stored under [`../evidence/`](../evidence/).

Use [`../analysis/final-results/`](../analysis/final-results/) for the
frozen trial selection, descriptive statistics, provenance and limitations.