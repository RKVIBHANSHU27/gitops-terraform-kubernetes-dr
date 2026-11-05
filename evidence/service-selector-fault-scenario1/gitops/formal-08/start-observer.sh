#!/usr/bin/env bash
set -euo pipefail
sudo systemd-run --unit=thesis-gitops-service-selector-fault-1m-08-observer --uid=ubuntu --property=Type=exec /bin/bash /home/ubuntu/recovery-evidence/gitops-service-selector-fault-1m-08/wait-and-measure.sh
sudo systemd-run --unit=thesis-gitops-service-selector-fault-1m-08-relay --uid=ubuntu --property=Type=exec /usr/bin/python3 -u /home/ubuntu/recovery-evidence/gitops-service-selector-fault-1m-08/relay-status.py
