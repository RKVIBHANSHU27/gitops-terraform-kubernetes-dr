#!/usr/bin/env bash
# Install k3s on a fresh replacement worker.
set -euo pipefail

if [[ "$EUID" -ne 0 ]]; then
    echo "Run this script with sudo on the replacement Ubuntu worker."
    exit 1
fi

if [[ "$#" -ne 2 ]]; then
    echo "Usage: sudo bash install-k3s-worker.sh SERVER_PRIVATE_IP TOKEN_FILE"
    exit 1
fi

if command -v k3s >/dev/null 2>&1 \
    || [[ -d /var/lib/rancher/k3s ]] \
    || [[ -d /etc/rancher/k3s ]]; then
    echo "An existing k3s installation or configuration was found."
    echo "No changes made."
    exit 1
fi

server_ip=$1
token_source=$2

if [[ ! -r "$token_source" || ! -s "$token_source" ]]; then
    echo "The token file must be readable and contain the cluster join token."
    exit 1
fi

installer=$(mktemp)
trap 'rm -f "$installer"' EXIT

curl --fail --show-error --location --retry 3 \
    https://get.k3s.io -o "$installer"

# Keep the token on the worker with access restricted to root.
install -D -m 600 "$token_source" /etc/rancher/k3s/join-token

INSTALL_K3S_VERSION='v1.36.5+k3s1' \
    sh "$installer" agent \
    --server "https://${server_ip}:6443" \
    --token-file /etc/rancher/k3s/join-token \
    --node-name k3s-worker-1

systemctl is-active --quiet k3s-agent
k3s --version

echo "Worker service is active."
echo "Next, verify that k3s-worker-1 is Ready from the server."
