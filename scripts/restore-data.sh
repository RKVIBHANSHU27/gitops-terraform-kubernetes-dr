#!/usr/bin/env bash
# Restore an S3 database backup into a fresh application volume.
set -euo pipefail

if [[ "$EUID" -ne 0 ]]; then
    echo "Run this script with sudo on the Ubuntu k3s server."
    exit 1
fi

if [[ "$#" -ne 2 ]]; then
    echo "Usage: sudo bash restore-data.sh S3_BACKUP_URI EXPECTED_SHA256"
    exit 1
fi

backup_uri=$1
expected_hash=${2,,}

if [[ "$backup_uri" != s3://* || ! "$expected_hash" =~ ^[0-9a-f]{64}$ ]]; then
    echo "Provide an S3 URI and a 64-character SHA-256 checksum."
    exit 1
fi

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
manifest="$repo_root/kubernetes/restore.yaml"

if [[ ! -f "$manifest" ]]; then
    echo "Missing restore manifest: $manifest"
    exit 1
fi

command -v aws >/dev/null
command -v k3s >/dev/null
kubectl=(k3s kubectl -n thesis-dr)

# The namespace and registry credentials must be prepared first.
"${kubectl[@]}" get namespace thesis-dr >/dev/null
"${kubectl[@]}" get secret ghcr-pull >/dev/null
"${kubectl[@]}" wait --for=condition=Ready node/k3s-worker-1 --timeout=180s

# Refuse an existing application, destination volume or restore helper.
for resource in deployment/dr-test-app pvc/dr-test-data-restored pod/dr-restore-helper; do
    existing=$("${kubectl[@]}" get "$resource" --ignore-not-found -o name)
    if [[ -n "$existing" ]]; then
        echo "Stop: $resource already exists. No data restored."
        exit 1
    fi
done

temporary=$(mktemp -d)
trap 'rm -rf "$temporary"' EXIT
backup="$temporary/records.sqlite3"

aws s3 cp "$backup_uri" "$backup" --region eu-west-1 --only-show-errors
printf '%s  %s\n' "$expected_hash" "$backup" | sha256sum --check

"${kubectl[@]}" apply -f "$manifest"
"${kubectl[@]}" wait --for=condition=Ready pod/dr-restore-helper --timeout=180s

# Exclusive creation prevents overwriting an existing database.
"${kubectl[@]}" exec -i dr-restore-helper -- python -c \
    "import sys, shutil; f=open('/data/records.sqlite3','xb'); shutil.copyfileobj(sys.stdin.buffer,f); f.close()" < "$backup"

"${kubectl[@]}" exec -i dr-restore-helper -- python - "$expected_hash" <<'PYTHON'
import hashlib
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

path = Path("/data/records.sqlite3")
digest = hashlib.sha256()
with path.open("rb") as backup_file:
    for block in iter(lambda: backup_file.read(1024 * 1024), b""):
        digest.update(block)

if digest.hexdigest() != sys.argv[1]:
    raise RuntimeError("Restored database checksum mismatch")

with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise RuntimeError("Restored database integrity check failed")
    count = db.execute("SELECT COUNT(*) FROM records").fetchone()[0]

print(f"PASS: checksum and SQLite integrity verified; {count} records restored.")
PYTHON

"${kubectl[@]}" delete pod dr-restore-helper --wait=true --timeout=60s
echo "Database restored. The application can now be deployed."
