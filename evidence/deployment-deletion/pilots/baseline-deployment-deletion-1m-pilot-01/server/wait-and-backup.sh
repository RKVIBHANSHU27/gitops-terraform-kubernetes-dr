#!/usr/bin/env bash
set -euo pipefail

repo=/home/ubuntu/gitops-terraform-kubernetes-dr
trial_dir=/home/ubuntu/recovery-evidence/baseline-deployment-deletion-1m-pilot-01
bucket=thesis-dr-backups-853377042744-eu-west-1
key=backups/observer/baseline-deployment-deletion-1m-pilot-01/writer-start.json

echo "Waiting for the observer's writer-start timestamp."
deadline=$((SECONDS + 1800))

while true; do
    if aws s3api get-object \
        --bucket "$bucket" --key "$key" \
        --region eu-west-1 \
        "$trial_dir/writer-start.json.partial" \
        > "$trial_dir/start-download.json" \
        2> "$trial_dir/start-download-error.txt"; then
        mv "$trial_dir/writer-start.json.partial" \
           "$trial_dir/writer-start.json"
        break
    fi

    if ! grep -q 'NoSuchKey' "$trial_dir/start-download-error.txt"; then
        cat "$trial_dir/start-download-error.txt" >&2
        exit 1
    fi

    if (( SECONDS >= deadline )); then
        echo "No start timestamp received within 30 minutes. Stopping."
        exit 1
    fi
    sleep 2
done

cd "$repo"
python3 experiments/run_scheduled_step.py \
    --reference-json "$trial_dir/writer-start.json" \
    --time-field at \
    --delay 60 \
    --max-lateness 5 \
    --output-dir "$trial_dir/backup-command" \
    --execute -- \
    sudo -n bash scripts/backup-data.sh \
    "s3://$bucket/backups/baseline-deployment-deletion-1m-pilot-01" \
    "$trial_dir/backup"
