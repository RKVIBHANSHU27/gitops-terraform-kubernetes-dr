#!/usr/bin/env bash
set -euo pipefail
sudo systemd-run --unit=thesis-gitops-deployment-deletion-1m-04-observer --uid=ubuntu --property=Type=exec /bin/bash /home/ubuntu/recovery-evidence/gitops-deployment-deletion-1m-04/wait-and-measure.sh
sudo systemd-run --unit=thesis-gitops-deployment-deletion-1m-04-relay --uid=ubuntu --property=Type=exec /usr/bin/python3 -u /home/ubuntu/recovery-evidence/gitops-deployment-deletion-1m-04/relay-status.py
