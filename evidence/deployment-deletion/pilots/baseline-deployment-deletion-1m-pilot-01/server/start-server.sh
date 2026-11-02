#!/usr/bin/env bash
set -euo pipefail
test -f "/home/ubuntu/recovery-evidence/baseline-deployment-deletion-1m-pilot-01/seed-verification.json"
sudo systemd-run --unit=thesis-baseline-deployment-deletion-1m-pilot-01-backup --uid=ubuntu --property=Type=exec /bin/bash /home/ubuntu/recovery-evidence/baseline-deployment-deletion-1m-pilot-01/wait-and-backup.sh
sudo systemd-run --unit=thesis-baseline-deployment-deletion-1m-pilot-01-control --uid=ubuntu --property=Type=exec /usr/bin/python3 -u /home/ubuntu/gitops-terraform-kubernetes-dr/experiments/deployment_deletion/deployment_trial_control.py --trial-id baseline-deployment-deletion-1m-pilot-01 --approach baseline --arm
