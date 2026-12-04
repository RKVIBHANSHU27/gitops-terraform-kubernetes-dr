# Kubernetes Disaster Recovery With and Without Argo CD

Code and evidence for the MSc Cloud Computing research project 

*Evaluating Kubernetes Disaster Recovery With and Without Argo CD on Terraform-Provisioned AWS
Infrastructure*.

The project compares two recovery workflows for a stateful Kubernetes application:
scripted recovery (baseline) and GitOps-assisted recovery with Argo CD. Both run on
the same Terraform-provisioned AWS infrastructure: a two-node k3s cluster in
`eu-west-1`, an independent observer and an S3 backup bucket. Argo CD restores
configuration only; when storage is lost, SQLite data is restored from S3 backups
in both workflows.

Full setup instructions are in the Configuration Manual submitted with the report.

## Experiments

| Scenario | Starting records | Baseline | GitOps |
| --- | --- | --- | --- |
| Service-selector fault | 1,000,000 | 10 | 10 |
| Deployment deletion | 1,000,000 | 10 | 10 |
| Worker reboot | 1,000,000 | 10 | 10 |
| Full-cluster replacement | 100,000 | 5 | 5 |
| Full-cluster replacement | 1,000,000 | 5 | 5 |

The 80 analysed trials were evaluated for recovery duration, missing acknowledged
writes, recovery-point gap and configuration consistency. Pilots and excluded
attempts are retained separately. Trial order was not randomised: baseline trials
ran first in Scenarios 2-4, and GitOps trials ran first in Scenario 1.

## Repository structure

| Path | Contents |
| --- | --- |
| `terraform/` | AWS infrastructure: EC2, security groups, IAM and the S3 bucket |
| `application/` | Python standard-library HTTP server with SQLite, Dockerfile and tests |
| `kubernetes/` | Application manifest and restore helper |
| `argocd/` | Argo CD Application definition |
| `scripts/` | Installation, backup, restore and recovery scripts |
| `experiments/` | Workload, observer, verifiers and per-scenario trial scripts |
| `monitoring/` | Prometheus, Grafana, Blackbox Exporter and Node Exporter |
| `systemd/` | Worker discovery service for the observer |
| `evidence/` | Raw evidence from every trial, pilot and setup check |
| `analysis/final-results/` | Frozen dataset of the 80 trials, checksums and analysis scripts |
| `analysis/attempt-register-...`, `analysis/results-audit-...` | Earlier audit runs (17 Nov 2026), kept as provenance |

## Verify and reproduce the analysis

No AWS access is needed. From the repository root (use `py` on Windows):

```
python analysis/final-results/verify_freeze.py
python analysis/final-results/verify_freeze.py --repository .
python analysis/final-results/statistical_analysis.py
python analysis/final-results/recovery_phases.py
python analysis/final-results/full_cluster_split.py
python analysis/final-results/worker_cpu_check.py
```

The dataset `final-freeze-20261126-v1` is pinned to commit
`78a1969446c90c44f0eb8cf3169b6086f8bee116`; the `--repository` check needs a Git
clone with that commit. The statistics script requires SciPy.

## Versions

Terraform 1.16.3 (AWS provider 6.67.0), k3s v1.36.5+k3s1, Argo CD v3.5.5,
Ubuntu 24.04.5 LTS, Docker 29.7.2, Python 3.12 (application), Python 3.14.2 and
SciPy 1.18.1 (analysis).

## Notes

- Records are synthetic. Terraform state, `.tfvars` files, credentials and
  database files are not committed.
- Before reproducing, use your own S3 bucket name and set
  `application_client_cidr` to your own IP address.
- Evidence files are kept exactly as recorded; editing them breaks the frozen
  dataset's checksums.
- Running the infrastructure incurs AWS charges. Empty the versioned bucket and
  run `terraform destroy` afterwards.

## Further documentation

[Application](application/README.md) -
[Terraform](terraform/README.md) -
[Experiments](experiments/README.md) -
[Monitoring](monitoring/README.md) -
[Final results](analysis/final-results/README.md) -
[Full-cluster runbook](experiments/full_cluster_scenario4/PILOT_RUNBOOK.md)