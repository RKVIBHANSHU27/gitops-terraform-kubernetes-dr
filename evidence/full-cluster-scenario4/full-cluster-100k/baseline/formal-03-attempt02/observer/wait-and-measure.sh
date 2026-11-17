#!/usr/bin/env bash
# Trial-local copy of the reviewed worker pilot helper.
# ID and frozen timing/seed settings are substituted by prepare_full_cluster_trial.py.
set -euo pipefail

repo=/home/ubuntu/gitops-terraform-kubernetes-dr
trial_dir=/home/ubuntu/recovery-evidence/baseline-full-cluster-100k-03-attempt02
bucket=thesis-dr-backups-853377042744-eu-west-1
prefix=backups/baseline-full-cluster-100k-03-attempt02
metadata_key="$prefix/backup-metadata.json"

mkdir "$trial_dir/backup"
echo "Waiting for the completed trial backup."
deadline=$((SECONDS + 1800))

while true; do
    found=$(aws s3api list-objects-v2 \
        --bucket "$bucket" --prefix "$metadata_key" \
        --query "Contents[?Key=='$metadata_key'].Key" \
        --output text --region eu-west-1)

    if [[ "$found" == "$metadata_key" ]]; then
        break
    fi

    if (( SECONDS >= deadline )); then
        echo "No backup received within 30 minutes. Stopping."
        exit 1
    fi
    sleep 2
done

aws s3api get-object \
    --bucket "$bucket" --key "$metadata_key" \
    --region eu-west-1 \
    "$trial_dir/backup/backup-metadata.json" \
    > "$trial_dir/backup/metadata-download.json"

read -r expected_hash version_id < <(
    python3 - "$trial_dir/backup/backup-metadata.json" <<'PYTHON'
import json
import re
import sys

with open(sys.argv[1]) as file:
    data = json.load(file)

if data.get("backup_uri") != "s3://thesis-dr-backups-853377042744-eu-west-1/backups/baseline-full-cluster-100k-03-attempt02/records-backup.sqlite3":
    raise SystemExit("Wrong trial backup URI.")
if data.get("backup_records", 0) <= 100000:
    raise SystemExit("Backup has no writes above the common starting seed.")
if not data["sqlite_integrity_verified"] or not data["s3_download_verified"]:
    raise SystemExit("Backup verification was not successful.")
if not re.fullmatch(r"[0-9a-f]{64}", data["backup_sha256"]):
    raise SystemExit("Invalid backup checksum.")
if not data.get("s3_version_id"):
    raise SystemExit("Backup version ID is missing.")

print(data["backup_sha256"], data["s3_version_id"])
PYTHON
)

aws s3api get-object \
    --bucket "$bucket" --key "$prefix/records-backup.sqlite3" \
    --version-id "$version_id" --region eu-west-1 \
    "$trial_dir/backup/records-backup.sqlite3" \
    > "$trial_dir/backup/download.json"

printf '%s  %s\n' "$expected_hash" \
    "$trial_dir/backup/records-backup.sqlite3" |
    sha256sum --check

cd "$repo"
python3 -u experiments/measure_recovery.py \
    --url-file /home/ubuntu/recovery-control/app-url.txt \
    --backup "$trial_dir/backup/records-backup.sqlite3" \
    --sha256 "$expected_hash" \
    --output-dir "$trial_dir/measurement" \
    --interval 0.5 --timeout 5 --successes 3 \
    --max-seconds 3600
