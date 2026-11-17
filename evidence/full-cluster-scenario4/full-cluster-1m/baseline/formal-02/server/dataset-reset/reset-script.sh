#!/usr/bin/env bash
# Reset the full-cluster trial database before measurement; preview is default.
set -euo pipefail

# Parse the trial ID and support a side-effect-free preview.
trial_id=${1:-}
mode=${2:---preview}
if [[ $# -gt 2 || ! "$trial_id" =~ ^(baseline|gitops)-full-cluster-(100k|1m)-(0[1-5]|pilot-[0-9]{2})(-attempt[0-9]{2})?$ ]]; then
    echo 'Usage: bash scripts/reset_full_cluster_dataset.sh TRIAL_ID [--preview|--execute]' >&2
    exit 2
fi
if [[ "$mode" != --preview && "$mode" != --execute ]]; then
    echo 'Choose --preview or --execute.' >&2
    exit 2
fi
if [[ "$mode" == --preview ]]; then
    echo "PREVIEW: $trial_id"
    echo 'Check prepared trial, stopped ArgoCD, pinned configuration and seed.'
    echo 'Back up current data to S3, replace only the app Deployment and PVC,'
    echo 'restore the pinned 100k or 1m seed, redeploy and verify every record.'
    echo 'No files created, no commands run against AWS or Kubernetes.'
    exit 0
fi

# Run as ubuntu so evidence stays with the trial preparation files.
if [[ $(id -un) != ubuntu ]]; then
    echo 'Run as ubuntu on the k3s server, without sudo around this script.' >&2
    exit 2
fi
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$repo"
# Bind this reset to the prepared trial and its frozen S3 seed version.
trial_dir="$HOME/recovery-evidence/$trial_id"
reset_dir="$trial_dir/dataset-reset"
bucket=thesis-dr-backups-853377042744-eu-west-1
revision=855a3412883f48306c9cdc10e1be07bf7ced99fa
kube=(sudo -n k3s kubectl --request-timeout=30s)

# Refuse previously started trials and preserve any earlier reset attempt.
python3 - "$trial_dir" "$trial_id" <<'PY'
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
meta = json.loads((p / 'trial.json').read_text())
if meta['trial_id'] != sys.argv[2] or meta['role'] != 'server':
    raise SystemExit('Wrong trial preparation or host role.')
for name in ('dataset-reset', 'seed-verification.json', 'controller-arm.started',
             'controller-inject.started', 'writer-start.json', 'backup', 'fault-control'):
    if (p / name).exists():
        raise SystemExit(f'Stop: existing {name}; preserve the previous attempt.')
PY
read -r seed_uri seed_hash seed_count seed_version < <(python3 - "$trial_dir/trial.json" <<'PY'
import json, re, sys
from pathlib import Path
record = json.loads(Path(sys.argv[1]).read_text())
uri = record['seed_uri']
digest = record['seed_sha256']
count = record['seed_records']
version = record['seed_s3_version_id']
if (not uri.startswith('s3://thesis-dr-backups-853377042744-eu-west-1/backups/')
        or not re.fullmatch('[a-f0-9]{64}', digest)
        or count not in (100_000, 1_000_000) or not version):
    raise SystemExit('Invalid frozen seed selection.')
print(uri, digest, count, version)
PY
)
# Refuse an active controller or a writer already started for this trial.
for name in backup control; do
    state=$(systemctl show "thesis-$trial_id-$name.service" --property=ActiveState --value)
    if [[ "$state" != inactive && "$state" != failed ]]; then
        echo "Stop: trial $name unit is $state." >&2
        exit 1
    fi
done
remote_start=$(aws s3api list-objects-v2 --bucket "$bucket" \
    --prefix "backups/observer/$trial_id/writer-start.json" \
    --query 'length(Contents || `[]`)' --output text --region eu-west-1)
[[ "$remote_start" == 0 ]] || { echo 'Stop: writer start already exists in S3.' >&2; exit 1; }

# Save a unique reset record. A failed attempt is retained for inspection.
mkdir "$reset_dir"
exec > >(tee -a "$reset_dir/reset.log") 2>&1
trap 'rc=$?; if (( rc != 0 )); then echo "RESET STOPPED (exit $rc). Keep this folder; do not rerun blindly."; fi' EXIT
date -u --iso-8601=seconds > "$reset_dir/started-at.txt"
git rev-parse HEAD > "$reset_dir/script-revision.txt"
cp -- "${BASH_SOURCE[0]}" "$reset_dir/reset-script.sh"

# Both approaches reset with ArgoCD stopped; GitOps is enabled again before its trial.
check_argo() {
    local suffix=$1
    "${kube[@]}" -n argocd get application dr-test-app -o json > "$reset_dir/argocd-$suffix.json"
    "${kube[@]}" -n argocd get deployments,statefulsets,pods -o json > "$reset_dir/controllers-$suffix.json"
    python3 - "$reset_dir" "$suffix" <<'PY'
import json, sys
from pathlib import Path
p, tag = Path(sys.argv[1]), sys.argv[2]
a = json.loads((p / f'argocd-{tag}.json').read_text())
policy = a['spec'].get('syncPolicy', {}).get('automated', {})
if policy.get('enabled') is not False or policy.get('selfHeal') is not False:
    raise SystemExit('Stop: ArgoCD automation must be explicitly disabled.')
for obj in json.loads((p / f'controllers-{tag}.json').read_text())['items']:
    if obj['kind'] == 'Pod' or obj['spec'].get('replicas', 1) != 0:
        raise SystemExit('Stop: ArgoCD pods/controllers are still present or enabled.')
PY
}
check_argo before

# Check the declared starting configuration against the pinned manifest.
git show "$revision:kubernetes/app.yaml" > "$reset_dir/desired.yaml"
"${kube[@]}" create --dry-run=client --validate=false -f "$reset_dir/desired.yaml" -o json > "$reset_dir/expected.json"
"${kube[@]}" -n thesis-dr get deployment/dr-test-app service/dr-test-app pvc/dr-test-data-restored -o json > "$reset_dir/actual-before.json"
python3 experiments/verify_configuration.py --expected "$reset_dir/expected.json" \
    --actual "$reset_dir/actual-before.json" --revision "$revision" --output "$reset_dir/configuration-before.json"
"${kube[@]}" wait --for=condition=Ready node/k3s-worker-1 --timeout=180s
[[ -z $("${kube[@]}" -n thesis-dr get pod/dr-restore-helper --ignore-not-found -o name) ]] || { echo 'Restore helper already exists.' >&2; exit 1; }

# Download and validate the original seed before removing any application resource.
seed_key=${seed_uri#s3://$bucket/}
aws s3api get-object --bucket "$bucket" --key "$seed_key" \
    --version-id "$seed_version" --region eu-west-1 \
    "$reset_dir/seed.sqlite3" > "$reset_dir/seed-download.json"
printf '%s  %s\n' "$seed_hash" "$reset_dir/seed.sqlite3" | sha256sum --check
python3 - "$reset_dir/seed.sqlite3" "$seed_count" <<'PY'
import sqlite3, sys
from pathlib import Path
from contextlib import closing
with closing(sqlite3.connect(Path(sys.argv[1]).resolve().as_uri() + '?mode=ro', uri=True)) as db:
    if db.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
        raise SystemExit('Seed integrity check failed.')
    if db.execute('SELECT COUNT(*) FROM records').fetchone()[0] != int(sys.argv[2]):
        raise SystemExit('Seed record count differs from trial metadata.')
print('Seed checksum, count and integrity passed.')
PY

# Preserve the current database using the existing verified S3 backup workflow.
# This backup protects the pre-reset application data, not the trial snapshot.
sudo -n bash scripts/backup-data.sh \
    "s3://$bucket/backups/before-reset/$trial_id" "$reset_dir/before-reset-backup"
sudo -n cat "$reset_dir/before-reset-backup/backup-metadata.json" > "$reset_dir/before-reset-metadata.json"
python3 - "$reset_dir/before-reset-metadata.json" <<'PY'
import json, sys
m = json.load(open(sys.argv[1]))
if not (m.get('sqlite_integrity_verified') and m.get('s3_download_verified') and m.get('s3_version_id')):
    raise SystemExit('Current-data backup was not fully verified; reset refused.')
PY
check_argo before_delete

# Stop if another operation replaced the resources while the backup was running.
"${kube[@]}" -n thesis-dr get deployment/dr-test-app service/dr-test-app pvc/dr-test-data-restored -o json > "$reset_dir/actual-before-delete.json"
python3 - "$reset_dir/actual-before.json" "$reset_dir/actual-before-delete.json" <<'PYGUARD'
import json, sys
before, after = [json.load(open(p))['items'] for p in sys.argv[1:]]
def identity(items):
    return {(x['kind'], x['metadata']['name']): x['metadata']['uid'] for x in items}
if identity(before) != identity(after):
    raise SystemExit('Application resources changed during reset preparation; deletion refused.')
PYGUARD

# Replace only this application's Deployment and PVC; keep Service and archived evidence.
"${kube[@]}" -n thesis-dr delete deployment/dr-test-app --cascade=foreground --wait=true --timeout=180s
"${kube[@]}" -n thesis-dr delete pvc/dr-test-data-restored --wait=true --timeout=180s
sudo -n bash scripts/restore-data.sh "$seed_uri" "$seed_hash"
"${kube[@]}" apply -f "$reset_dir/desired.yaml"
"${kube[@]}" -n thesis-dr rollout status deployment/dr-test-app --timeout=180s

# Verify all seed fields through the app, then require an exact starting count.
app_ip=$("${kube[@]}" -n thesis-dr get service dr-test-app -o jsonpath='{.spec.clusterIP}')
python3 experiments/verify_backup.py --backup "$reset_dir/seed.sqlite3" \
    --url "http://$app_ip:8080" --output-dir "$reset_dir/verification"
python3 - "$reset_dir/verification/verification.json" "$seed_hash" "$seed_count" <<'PY'
import json, sys
v = json.load(open(sys.argv[1]))
if not (v['backup_records_verified'] and v['backup_sha256'] == sys.argv[2]
        and v['backup_records'] == int(sys.argv[3])
        and v['application_records'] == int(sys.argv[3])
        and v['additional_records'] == 0):
    raise SystemExit('Exact seed reset verification failed.')
PY
"${kube[@]}" -n thesis-dr get deployment/dr-test-app service/dr-test-app pvc/dr-test-data-restored -o json > "$reset_dir/actual-after.json"
python3 experiments/verify_configuration.py --expected "$reset_dir/expected.json" \
    --actual "$reset_dir/actual-after.json" --revision "$revision" --output "$reset_dir/configuration-after.json"

# Publish seed proof only after data and configuration checks both succeed.
python3 - "$reset_dir/verification/verification.json" "$trial_dir/seed-verification.json" <<'PY'
import sys
from pathlib import Path
with Path(sys.argv[2]).open('xb') as out:
    out.write(Path(sys.argv[1]).read_bytes())
PY
date -u --iso-8601=seconds > "$reset_dir/completed-at.txt"
echo "PASS: exactly $seed_count seed records verified. Evidence: $reset_dir"
echo 'No workload, observer measurement or formal fault was started.'
