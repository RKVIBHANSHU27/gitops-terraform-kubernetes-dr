#!/usr/bin/env bash
# Trial-local copy of the reviewed worker pilot helper.
# ID and frozen timing/seed settings are substituted by prepare_full_cluster_trial.py.
set -euo pipefail

repo=/home/ubuntu/gitops-terraform-kubernetes-dr
trial_dir=/home/ubuntu/recovery-evidence/baseline-full-cluster-100k-04-attempt02
bucket=thesis-dr-backups-853377042744-eu-west-1
key=backups/observer/baseline-full-cluster-100k-04-attempt02/writer-start.json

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
    "s3://$bucket/backups/baseline-full-cluster-100k-04-attempt02" \
    "$trial_dir/backup"
