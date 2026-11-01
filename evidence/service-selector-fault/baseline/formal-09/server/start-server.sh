#!/usr/bin/env bash
set -euo pipefail
test -f "/home/ubuntu/recovery-evidence/baseline-service-selector-fault-1m-19/seed-verification.json"
sudo systemd-run --unit=thesis-baseline-service-selector-fault-1m-19-backup --uid=ubuntu --property=Type=exec /bin/bash /home/ubuntu/recovery-evidence/baseline-service-selector-fault-1m-19/wait-and-backup.sh
sudo systemd-run --unit=thesis-baseline-service-selector-fault-1m-19-control --uid=ubuntu --property=Type=exec /usr/bin/python3 -u /home/ubuntu/gitops-terraform-kubernetes-dr/experiments/service_trial_control.py --trial-id baseline-service-selector-fault-1m-19 --approach baseline --arm
