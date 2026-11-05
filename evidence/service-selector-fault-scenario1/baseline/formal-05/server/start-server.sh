#!/usr/bin/env bash
set -euo pipefail
test -f "/home/ubuntu/recovery-evidence/baseline-service-selector-fault-1m-15/seed-verification.json"
sudo systemd-run --unit=thesis-baseline-service-selector-fault-1m-15-backup --uid=ubuntu --property=Type=exec /bin/bash /home/ubuntu/recovery-evidence/baseline-service-selector-fault-1m-15/wait-and-backup.sh
sudo systemd-run --unit=thesis-baseline-service-selector-fault-1m-15-control --uid=ubuntu --property=Type=exec /usr/bin/python3 -u /home/ubuntu/gitops-terraform-kubernetes-dr/experiments/service_trial_control.py --trial-id baseline-service-selector-fault-1m-15 --approach baseline --arm
