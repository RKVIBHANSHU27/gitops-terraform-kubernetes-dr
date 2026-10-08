#!/usr/bin/env bash
# Install k3s on a fresh replacement server.
set -euo pipefail

if [[ "$EUID" -ne 0 ]]; then
    echo "Run this script with sudo on the replacement Ubuntu server."
    exit 1
fi

if command -v k3s >/dev/null 2>&1 \
    || [[ -d /var/lib/rancher/k3s ]] \
    || [[ -d /etc/rancher/k3s ]]; then
    echo "An existing k3s installation or configuration was found."
    echo "No changes made."
    exit 1
fi

installer=$(mktemp)
trap 'rm -f "$installer"' EXIT

curl --fail --show-error --location --retry 3 \
    https://get.k3s.io -o "$installer"

INSTALL_K3S_VERSION='v1.36.5+k3s1' \
    sh "$installer" server --node-name k3s-server-1

# Wait for the server node to register.
for attempt in {1..30}; do
    if k3s kubectl --request-timeout=5s \
        get node k3s-server-1 >/dev/null 2>&1; then
        break
    fi
    sleep 2
done

k3s kubectl --request-timeout=5s get node k3s-server-1

k3s kubectl wait --for=condition=Ready \
    node/k3s-server-1 --timeout=180s

k3s --version
k3s kubectl get nodes -o wide
