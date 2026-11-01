#!/usr/bin/env bash
set -euo pipefail
sudo systemd-run --unit=thesis-baseline-service-selector-fault-1m-19-observer --uid=ubuntu --property=Type=exec /bin/bash /home/ubuntu/recovery-evidence/baseline-service-selector-fault-1m-19/wait-and-measure.sh
sudo systemd-run --unit=thesis-baseline-service-selector-fault-1m-19-relay --uid=ubuntu --property=Type=exec /usr/bin/python3 -u /home/ubuntu/recovery-evidence/baseline-service-selector-fault-1m-19/relay-status.py
