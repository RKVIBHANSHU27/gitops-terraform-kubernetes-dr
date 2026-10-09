#!/usr/bin/env bash
# Prepare the application namespace and private image-pull secret.
set -euo pipefail

if [[ "$EUID" -ne 0 ]]; then
    echo "Run this script with sudo on the Ubuntu k3s server."
    exit 1
fi

if [[ "$#" -gt 1 ]]; then
    echo "Usage: sudo bash prepare-app.sh [DOCKER_CONFIG_FILE]"
    exit 1
fi

command -v k3s >/dev/null
namespace=$(k3s kubectl get namespace thesis-dr --ignore-not-found -o name)

if [[ -n "$namespace" ]]; then
    secret_type=$(k3s kubectl -n thesis-dr get secret ghcr-pull \
        --ignore-not-found -o jsonpath='{.type}')
    if [[ "$secret_type" == "kubernetes.io/dockerconfigjson" ]]; then
        echo "Namespace exists. Existing ghcr-pull secret kept."
        exit 0
    elif [[ -n "$secret_type" ]]; then
        echo "The existing ghcr-pull secret has an unexpected type."
        exit 1
    fi
fi

registry_file=${1:-}
if [[ -z "$registry_file" || ! -r "$registry_file" ]]; then
    echo "Provide a readable Docker config file containing GHCR credentials."
    echo "Keep that credential file outside the Git repository."
    exit 1
fi

# Validate the credential structure without printing its contents.
python3 - "$registry_file" <<'PYTHON'
import base64
import json
import sys
from pathlib import Path

try:
    config = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8-sig"))
    auth = config["auths"]["ghcr.io"]["auth"]
    username, token = base64.b64decode(auth, validate=True).decode().split(":", 1)
    if not username or not token:
        raise ValueError()
except (OSError, ValueError, KeyError, TypeError):
    raise SystemExit("Invalid config: GHCR username and token are required.")

print("GHCR credential file structure checked.")
PYTHON

if [[ -z "$namespace" ]]; then
    k3s kubectl create namespace thesis-dr
fi

k3s kubectl -n thesis-dr create secret generic ghcr-pull \
    --from-file=".dockerconfigjson=$registry_file" \
    --type=kubernetes.io/dockerconfigjson

echo "Application namespace and registry secret prepared."
