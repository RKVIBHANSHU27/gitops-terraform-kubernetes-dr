#!/usr/bin/env bash
set -euo pipefail
test -f "/home/ubuntu/recovery-evidence/gitops-service-selector-fault-1m-05/seed-verification.json"
sudo systemd-run --unit=thesis-gitops-service-selector-fault-1m-05-backup --uid=ubuntu --property=Type=exec /bin/bash /home/ubuntu/recovery-evidence/gitops-service-selector-fault-1m-05/wait-and-backup.sh
sudo systemd-run --unit=thesis-gitops-service-selector-fault-1m-05-control --uid=ubuntu --property=Type=exec /usr/bin/python3 -u /home/ubuntu/gitops-terraform-kubernetes-dr/experiments/service_trial_control.py --trial-id gitops-service-selector-fault-1m-05 --approach gitops --arm
