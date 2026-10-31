#!/usr/bin/env bash
set -euo pipefail
test -f "/home/ubuntu/recovery-evidence/gitops-service-selector-fault-1m-08/seed-verification.json"
sudo systemd-run --unit=thesis-gitops-service-selector-fault-1m-08-backup --uid=ubuntu --property=Type=exec /bin/bash /home/ubuntu/recovery-evidence/gitops-service-selector-fault-1m-08/wait-and-backup.sh
sudo systemd-run --unit=thesis-gitops-service-selector-fault-1m-08-control --uid=ubuntu --property=Type=exec /usr/bin/python3 -u /home/ubuntu/gitops-terraform-kubernetes-dr/experiments/service_trial_control.py --trial-id gitops-service-selector-fault-1m-08 --approach gitops --arm
