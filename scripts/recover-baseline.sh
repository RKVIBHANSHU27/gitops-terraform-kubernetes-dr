#!/usr/bin/env bash
# Recover the application on a prepared k3s cluster, without ArgoCD.
set -euo pipefail

if [[ "$EUID" -ne 0 ]]; then
    echo "Run this script with sudo on the Ubuntu k3s server."
    exit 1
fi

if [[ "$#" -lt 3 || "$#" -gt 4 ]]; then
    echo "Usage: sudo bash recover-baseline.sh S3_BACKUP_URI SHA256 EVIDENCE_DIR [DOCKER_CONFIG_FILE]"
    exit 1
fi

backup_uri=$1
expected_hash=${2,,}
evidence_dir=$3
registry_file=${4:-}

if [[ "$backup_uri" != s3://* || ! "$expected_hash" =~ ^[0-9a-f]{64}$ ]]; then
    echo "Provide an S3 URI and a 64-character SHA-256 checksum."
    exit 1
fi

if [[ -e "$evidence_dir" ]]; then
    echo "Evidence directory already exists. Choose a new directory."
    exit 1
fi

for tool in aws k3s python3 curl; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        echo "Required command is missing: $tool"
        exit 1
    fi
done

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

# Refuse existing application resources before changing the cluster.
namespace=$(k3s kubectl get namespace thesis-dr --ignore-not-found -o name)
if [[ -n "$namespace" ]]; then
    for resource in deployment/dr-test-app pvc/dr-test-data-restored pod/dr-restore-helper; do
        existing=$(k3s kubectl -n thesis-dr get "$resource" --ignore-not-found -o name)
        if [[ -n "$existing" ]]; then
            echo "Stop: $resource already exists. No recovery started."
            exit 1
        fi
    done
fi

temporary=$(mktemp -d)
trap 'rm -rf "$temporary"' EXIT

# Retain a checked local copy for the final record comparison.
aws s3 cp "$backup_uri" "$temporary/backup.sqlite3" \
    --region eu-west-1 --only-show-errors
printf '%s  %s\n' "$expected_hash" "$temporary/backup.sqlite3" | sha256sum --check

bash "$repo_root/scripts/prepare-app.sh" "$registry_file"
bash "$repo_root/scripts/restore-data.sh" "$backup_uri" "$expected_hash"

k3s kubectl apply -f "$repo_root/kubernetes/app.yaml"
k3s kubectl -n thesis-dr rollout status deployment/dr-test-app --timeout=180s

app_ip=$(k3s kubectl -n thesis-dr get service dr-test-app \
    -o jsonpath='{.spec.clusterIP}')
app_url="http://${app_ip}:8080"

curl --fail --show-error --silent --max-time 10 "$app_url/healthz"

python3 "$repo_root/experiments/verify_backup.py" \
    --backup "$temporary/backup.sqlite3" \
    --url "$app_url" \
    --output-dir "$evidence_dir"

echo "Baseline application recovery verified."
echo "Evidence saved to: $evidence_dir"
