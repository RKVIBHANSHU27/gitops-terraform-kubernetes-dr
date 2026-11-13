#!/usr/bin/env bash
# One launch on each replacement node after the pinned AWS CLI is installed.
set -euo pipefail

if [[ $# -lt 2 || $# -gt 3 ]]; then
    echo 'Usage: bash start_fresh_node.sh TRIAL_ID server|worker [NEW_SERVER_PRIVATE_IP]' >&2
    exit 2
fi
trial=$1
role=$2
server_ip=${3:-}
if [[ ! $trial =~ ^(baseline|gitops)-full-cluster-(100k|1m)-(0[1-5]|pilot-[0-9]{2})(-attempt[0-9]{2})?$ ]]; then
    echo 'Invalid trial ID' >&2; exit 2
fi
if [[ $role != server && $role != worker ]]; then
    echo 'Role must be server or worker' >&2; exit 2
fi
if [[ $role == worker && ! $server_ip =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]]; then
    echo 'Worker needs the replacement server private IP' >&2; exit 2
fi
if [[ $role == server && -n $server_ip ]]; then
    echo 'Do not pass a server IP for the server role' >&2; exit 2
fi
if [[ $EUID -eq 0 ]]; then
    echo 'Run as ubuntu, not root' >&2; exit 2
fi
command -v aws >/dev/null || { echo 'Install AWS CLI v2 before starting' >&2; exit 2; }
bucket=thesis-dr-backups-853377042744-eu-west-1
region=eu-west-1
control="$HOME/recovery-control"
repo="$HOME/gitops-terraform-kubernetes-dr"
if [[ -e $repo || -e "$HOME/recovery-evidence/$trial" ]]; then
    echo 'Repository or trial evidence already exists on this node; preserve attempt' >&2; exit 2
fi
install -d -m 700 "$control"
metadata="$control/repository-archive.json"
archive="$control/repository.tar.gz"
if [[ -e $metadata || -e $archive ]]; then
    echo 'Existing repository archive file; preserve attempt' >&2; exit 2
fi
aws s3 cp "s3://$bucket/backups/$trial/server-evidence/repository-archive.json" "$metadata" --region "$region" --only-show-errors
aws s3 cp "s3://$bucket/backups/$trial/recovery-prerequisite/repository.tar.gz" "$archive" --region "$region" --only-show-errors
python3 - "$metadata" "$archive" "$trial" "$bucket" <<'PY'
import hashlib, json, re, sys
meta, archive, trial, bucket = sys.argv[1:]
record = json.load(open(meta, encoding='utf-8'))
expected = f's3://{bucket}/backups/{trial}/recovery-prerequisite/repository.tar.gz'
if record.get('s3_uri') != expected or not re.fullmatch('[0-9a-f]{40}', record.get('code_revision', '')):
    raise SystemExit('Wrong repository archive identity')
digest = hashlib.sha256()
with open(archive, 'rb') as source:
    for block in iter(lambda: source.read(1024 * 1024), b''):
        digest.update(block)
if digest.hexdigest() != record.get('sha256'):
    raise SystemExit('Repository archive checksum mismatch')
print('Verified source revision:', record['code_revision'][:7])
PY
mkdir -m 700 "$repo"
tar -xzf "$archive" -C "$repo" --no-same-owner --no-same-permissions
cd "$repo"
if [[ $role == server ]]; then
    exec python3 experiments/full_cluster_scenario4/run_replacement_recovery.py \
        --trial-id "$trial" --role server --phase all --execute
else
    exec python3 experiments/full_cluster_scenario4/run_replacement_recovery.py \
        --trial-id "$trial" --role worker --phase all --server-ip "$server_ip" --execute
fi
