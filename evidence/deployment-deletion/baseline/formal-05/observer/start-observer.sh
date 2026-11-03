#!/usr/bin/env bash
set -euo pipefail
sudo systemd-run --unit=thesis-baseline-deployment-deletion-1m-05-observer --uid=ubuntu --property=Type=exec /bin/bash /home/ubuntu/recovery-evidence/baseline-deployment-deletion-1m-05/wait-and-measure.sh
sudo systemd-run --unit=thesis-baseline-deployment-deletion-1m-05-relay --uid=ubuntu --property=Type=exec /usr/bin/python3 -u /home/ubuntu/recovery-evidence/baseline-deployment-deletion-1m-05/relay-status.py
