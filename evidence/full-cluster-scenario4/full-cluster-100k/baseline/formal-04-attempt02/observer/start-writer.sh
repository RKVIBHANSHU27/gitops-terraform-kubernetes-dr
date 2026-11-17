#!/usr/bin/env bash
# Trial-local copy of the reviewed worker pilot helper.
# ID and frozen timing/seed settings are substituted by prepare_full_cluster_trial.py.
set -euo pipefail
trial_dir=/home/ubuntu/recovery-evidence/baseline-full-cluster-100k-04-attempt02
repo=/home/ubuntu/gitops-terraform-kubernetes-dr
unit=thesis-baseline-full-cluster-100k-04-attempt02-writer

test "$(timedatectl show --property=NTPSynchronized --value)" = yes
test -f "$trial_dir/seed-verification.json"
test ! -e "$trial_dir/acknowledgements.csv"
test ! -e "$trial_dir/acknowledgements.csv.attempts.jsonl"
test ! -e "$trial_dir/acknowledgements.csv.start.json"
test ! -e "$trial_dir/writer.stop"
app_url=$(cat "$HOME/recovery-control/app-url.txt")
curl --fail --silent --show-error --max-time 10 "$app_url/healthz"
echo
sudo systemd-run --unit="$unit" --uid=ubuntu --property=Type=exec \
    /usr/bin/python3 -u "$repo/experiments/write_load.py" \
    --url-file "$HOME/recovery-control/app-url.txt" \
    --log "$trial_dir/acknowledgements.csv" \
    --interval 1 --duration 4200 --timeout 5 \
    --stop-file "$trial_dir/writer.stop"

deadline=$((SECONDS + 15))
until [ -s "$trial_dir/acknowledgements.csv.start.json" ]; do
    if (( SECONDS >= deadline )); then
        touch "$trial_dir/writer.stop"
        echo "No writer start timestamp; stop requested. Inspect the writer log."
        exit 1
    fi
    sleep 1
done
cp "$trial_dir/acknowledgements.csv.start.json" "$trial_dir/writer-start.json"
if ! aws s3api put-object \
    --bucket thesis-dr-backups-853377042744-eu-west-1 \
    --key backups/observer/baseline-full-cluster-100k-04-attempt02/writer-start.json \
    --body "$trial_dir/writer-start.json" --if-none-match '*' \
    --region eu-west-1 > "$trial_dir/writer-start-upload.json"; then
    touch "$trial_dir/writer.stop"
    echo "Start handoff failed; writer stop requested. Inspect evidence before continuing."
    exit 1
fi
echo "Writer started; timestamp delivered to the server."
cat "$trial_dir/writer-start.json"
