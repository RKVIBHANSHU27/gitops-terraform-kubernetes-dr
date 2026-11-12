# Scenario 4: first 1m pilot, operator runbook

This package has **not** been run against your AWS account. Run a baseline
pilot and then a matched GitOps pilot before any formal IDs. Use a fresh ID
for every stopped attempt. Never paste token or passphrase into chat, a
command argument, the repository, or an evidence log.

## One-time setup, old server

Copy the scenario 4 folder into `experiments/full_cluster_scenario4/`,
`scripts/reset_full_cluster_dataset.sh` into `scripts/`, and the updated
`terraform/worker.tf` into the repo. The latter attaches the
existing backup instance profile to the replacement worker so that its
recovery commands can read the encrypted join token and committed archive.
Review and commit both paths, then pull the same commit on old server and observer.
All code and the pinned application manifest must be the same on both hosts.

Create a 1m seed manifest from the pinned seed in S3, using its exact version:

```bash
cd /home/ubuntu/gitops-terraform-kubernetes-dr
bucket=thesis-dr-backups-853377042744-eu-west-1
seed_key=backups/capacity-1m-aws-XBV3xL/records-backup.sqlite3
seed_version=$(aws s3api head-object --bucket "$bucket" --key "$seed_key" --region eu-west-1 --query VersionId --output text)
test -n "$seed_version" && test "$seed_version" != None
mkdir -p "$HOME/recovery-control/full-cluster-seeds"
aws s3api get-object --bucket "$bucket" --key "$seed_key" --version-id "$seed_version" --region eu-west-1 "$HOME/recovery-control/full-cluster-seeds/seed-1m.sqlite3" > "$HOME/recovery-control/full-cluster-seeds/seed-1m-download.json"
python3 experiments/full_cluster_scenario4/prepare_full_cluster_seed.py register --downloaded-sqlite "$HOME/recovery-control/full-cluster-seeds/seed-1m.sqlite3" --download-receipt "$HOME/recovery-control/full-cluster-seeds/seed-1m-download.json" --seed-records 1000000 --expected-sha256 cd395385b7a27a14c48fdffbf42669e7426973f0ab0bb2ad69e6c0eb8de0b617 --s3-uri "s3://$bucket/$seed_key" --version-id "$seed_version" --output "$HOME/recovery-control/full-cluster-seeds/seed-1m-manifest.json"
```

For the 100k pair, create one seed only after the 1m pilot validates the
workflow. Run `prepare_full_cluster_seed.py build-100k --source PATH_TO_PINNED_1M_SQLITE
--output PATH_TO_NEW_100K_SQLITE --metadata PATH_TO_CANDIDATE_JSON` against
the downloaded 1m seed above. Upload the 100k output to a **unique** S3 key,
record the returned version ID, download that exact version independently,
retain the `get-object` JSON response and call `prepare_full_cluster_seed.py register`
with `--download-receipt`, `--seed-records 100000` and the
candidate checksum. Keep the seed manifest outside Git and give both hosts
the same verified copy. Do not treat the two starting sizes as equivalent.

## Before each pilot, old server

Start with `baseline-full-cluster-1m-pilot-04`; choose a different unused ID
for GitOps. Put the reviewed manifest on both old server and observer at
`$HOME/recovery-control/full-cluster-seeds/seed-1m-manifest.json`.

Stop Argo CD after confirming the trial path and S3 prefixes are unused:

```bash
cd /home/ubuntu/gitops-terraform-kubernetes-dr
trial=baseline-full-cluster-1m-pilot-04
test ! -e "$HOME/recovery-evidence/$trial"
sudo -n k3s kubectl get nodes
sudo -n k3s kubectl -n thesis-dr get deployment/dr-test-app pvc/dr-test-data-restored
sudo -n k3s kubectl -n argocd patch application/dr-test-app --type=merge -p '{"spec":{"syncPolicy":{"automated":{"enabled":false,"selfHeal":false,"prune":false}}}}'
sudo -n k3s kubectl -n argocd scale deployment --all --replicas=0
sudo -n k3s kubectl -n argocd scale statefulset --all --replicas=0
for i in $(seq 1 60); do [ -z "$(sudo -n k3s kubectl -n argocd get pods -o name)" ] && break; sleep 2; done
sudo -n k3s kubectl -n argocd get application/dr-test-app -o jsonpath='{.spec.syncPolicy.automated.enabled}{" "}{.spec.syncPolicy.automated.selfHeal}{"\n"}'
sudo -n k3s kubectl -n argocd get deployments,statefulsets,pods
python3 experiments/full_cluster_scenario4/automate_full_cluster_trial.py --trial-id "$trial" --role server --seed-manifest "$HOME/recovery-control/full-cluster-seeds/seed-1m-manifest.json" --execute
```

The server command resets and verifies the exact seed, publishes a writer
handoff, creates a versioned trial backup, archives old-server evidence and
the committed repo, and publishes a final archive marker. It does **not**
replace nodes. Run the observer command concurrently in another terminal:

```bash
cd /home/ubuntu/gitops-terraform-kubernetes-dr
trial=baseline-full-cluster-1m-pilot-04
test ! -e "$HOME/recovery-evidence/$trial"
timedatectl show --property=NTPSynchronized --value
python3 experiments/full_cluster_scenario4/automate_full_cluster_trial.py --trial-id "$trial" --role observer --seed-manifest "$HOME/recovery-control/full-cluster-seeds/seed-1m-manifest.json" --execute
```

The observer verifies seed/monitoring, starts measurement and the external
writer, then publishes recent status. It stays running during node replacement.

## Laptop fault, while the observer is healthy

Use a new large-artifacts folder. Run from PowerShell. The controller will
refuse a stale observer, missing server archive, wrong backup, clock drift,
or a Terraform plan with changes beyond the two cluster nodes.

```powershell
Set-Location 'D:\Thesis\gitops-terraform-kubernetes-dr'
$trial = 'baseline-full-cluster-1m-pilot-04'
$large = "D:\Thesis\recovery-large-artifacts\full-cluster-scenario4\pilots\$trial"
& .\experiments\full_cluster_scenario4\control_full_cluster_trial.ps1 -TrialId $trial -EvidenceFolder $large
& .\experiments\full_cluster_scenario4\control_full_cluster_trial.ps1 -TrialId $trial -EvidenceFolder $large -Execute
```

Keep the terminal open through Terraform apply. Its start time is the fixed
fault request reference; the observer records the first failed probe
separately. A missed five-second deadline is a failed attempt.

## Repeatable replacement-node bootstrap

Use the same committed `bootstrap_full_cluster_trial.py` for both approaches.
On **each** replacement node, first install `awscli` if missing, download the
committed repository archive and `repository-archive.json`, verify its SHA-256,
and extract it exactly as in the commands below. This first download cannot be
performed by a script inside the archive that has not been downloaded yet.
Keep these operator actions and their UTC timestamps in the attempt record.

After the verified extraction, the new server runs the install phase; the
new worker runs its install phase with the **new** server private IP from
Terraform; the new server runs the recovery phase. Use the *same order* in
baseline and GitOps. Each command previews without `--execute`:

```bash
cd "$HOME/gitops-terraform-kubernetes-dr"
trial=baseline-full-cluster-1m-pilot-08  # choose a checked, unused ID
python3 experiments/full_cluster_scenario4/bootstrap_full_cluster_trial.py \
  --trial-id "$trial" --role server --phase install --execute

# On the new worker, after extracting the same archive:
trial=baseline-full-cluster-1m-pilot-08  # use the identical ID as the server
python3 experiments/full_cluster_scenario4/bootstrap_full_cluster_trial.py \
  --trial-id "$trial" --role worker --phase install \
  --server-ip NEW_SERVER_PRIVATE_IP --execute

# Back on the new server, only after the worker joins:
python3 experiments/full_cluster_scenario4/bootstrap_full_cluster_trial.py \
  --trial-id "$trial" --role server --phase recover --execute
```

The server installation encrypts the fresh join token and sends only its
encrypted form to S3. OpenSSL asks for its passphrase on the terminal; enter
the same passphrase on the worker. The recovery phase prompts for the existing
registry-config passphrase, and GitOps also prompts for a repository-read token.
The script uses the existing timestamped step recorder and existing recovery
scripts. Do not put passphrases or tokens into command arguments, the repo, or
evidence. It removes local cleartext credential files after use. An interrupted
phase stays in the attempt record; start a new attempt rather than overwrite it.

This automates the repeated commands **after** repo extraction. Archive
download, credential entry, and phase launches remain operator actions and
contribute to observed recovery time. Record them for both approaches. Run a
new matched 1m pair with this exact procedure before any formal ID; the older
pilots used a different bootstrap process and remain pilot evidence only.

The individual commands below remain a diagnostic fallback. Do not switch to
them in one approach during a comparative pilot without repeating the matched
pair under the same procedure.

## Replacement server and worker: diagnostic steps

Use browser SSH on the **new** instances. Confirm the replacement worker has
the instance profile before its S3 downloads. First install `awscli` on each new
node if absent (`sudo apt-get update && sudo apt-get install -y awscli`).
Do not use the old join token. On the new server, get the committed repo
archive and its hash from S3, validate it, then extract:

```bash
trial=baseline-full-cluster-1m-pilot-04
bucket=thesis-dr-backups-853377042744-eu-west-1
mkdir -p "$HOME/recovery-control" "$HOME/gitops-terraform-kubernetes-dr" "$HOME/recovery-evidence/$trial"
aws s3 cp "s3://$bucket/backups/$trial/server-evidence/repository-archive.json" "$HOME/recovery-control/repository-archive.json" --region eu-west-1
aws s3 cp "s3://$bucket/backups/$trial/recovery-prerequisite/repository.tar.gz" "$HOME/recovery-control/repository.tar.gz" --region eu-west-1
python3 - "$HOME/recovery-control/repository.tar.gz" "$HOME/recovery-control/repository-archive.json" <<'PY'
import hashlib,json,sys
assert hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest() == json.load(open(sys.argv[2]))['sha256']
PY
tar -xzf "$HOME/recovery-control/repository.tar.gz" -C "$HOME/gitops-terraform-kubernetes-dr"
cd "$HOME/gitops-terraform-kubernetes-dr"
python3 experiments/full_cluster_scenario4/complete_full_cluster_trial.py step --evidence-dir "$HOME/recovery-evidence/$trial" --name k3s-server --execute -- sudo -n bash scripts/install-k3s-server.sh
```

Encrypt the **new** join token without printing it, using a newly chosen
passphrase retained outside evidence. The worker decrypts to a root-only
temporary file and installs with the fresh server private IP from Terraform:

```bash
# New server terminal
sudo openssl enc -aes-256-cbc -pbkdf2 -salt -in /var/lib/rancher/k3s/server/agent-token -out "$HOME/recovery-control/join-token.enc"
sudo chown ubuntu:ubuntu "$HOME/recovery-control/join-token.enc"
chmod 600 "$HOME/recovery-control/join-token.enc"
aws s3api put-object --bucket "$bucket" --key "backups/$trial/recovery-prerequisite/join-token.enc" --body "$HOME/recovery-control/join-token.enc" --if-none-match '*' --region eu-west-1 > "$HOME/recovery-control/join-upload.json"
```

```bash
# New worker terminal, after obtaining fresh SERVER_PRIVATE_IP from laptop Terraform output
trial=baseline-full-cluster-1m-pilot-04
bucket=thesis-dr-backups-853377042744-eu-west-1
SERVER_PRIVATE_IP=REPLACE_FROM_TERRAFORM_OUTPUT
mkdir -p "$HOME/recovery-control" "$HOME/gitops-terraform-kubernetes-dr" "$HOME/recovery-evidence/$trial"
aws s3 cp "s3://$bucket/backups/$trial/recovery-prerequisite/repository.tar.gz" "$HOME/recovery-control/repository.tar.gz" --region eu-west-1
aws s3 cp "s3://$bucket/backups/$trial/server-evidence/repository-archive.json" "$HOME/recovery-control/repository-archive.json" --region eu-west-1
python3 - "$HOME/recovery-control/repository.tar.gz" "$HOME/recovery-control/repository-archive.json" <<'PY'
import hashlib,json,sys
assert hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest() == json.load(open(sys.argv[2]))['sha256']
PY
tar -xzf "$HOME/recovery-control/repository.tar.gz" -C "$HOME/gitops-terraform-kubernetes-dr"
aws s3 cp "s3://$bucket/backups/$trial/recovery-prerequisite/join-token.enc" "$HOME/recovery-control/join-token.enc" --region eu-west-1
sudo openssl enc -d -aes-256-cbc -pbkdf2 -in "$HOME/recovery-control/join-token.enc" -out /root/thesis-join-token
cd "$HOME/gitops-terraform-kubernetes-dr"
python3 experiments/full_cluster_scenario4/complete_full_cluster_trial.py step --evidence-dir "$HOME/recovery-evidence/$trial" --name k3s-worker --execute -- sudo -n bash scripts/install-k3s-worker.sh "$SERVER_PRIVATE_IP" /root/thesis-join-token
sudo rm -f /root/thesis-join-token
aws s3 cp "$HOME/recovery-evidence/$trial/" "s3://$bucket/backups/$trial/worker-steps/" --recursive --region eu-west-1 --only-show-errors
```

On the new server, decrypt and validate the **same** GHCR pull configuration
from the earlier prerequisite object into a private file. The password is
typed to OpenSSL and never stored in the command or evidence:

```bash
aws s3 cp "s3://$bucket/backups/gitops-cluster-1m-pilot-03/recovery-prerequisite/ghcr-pull.enc" "$HOME/recovery-control/ghcr-pull.enc" --region eu-west-1
umask 077
openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -in "$HOME/recovery-control/ghcr-pull.enc" -out "$HOME/recovery-control/dockerconfig.json"
python3 - "$HOME/recovery-control/dockerconfig.json" <<'PY'
import json,sys
cfg=json.load(open(sys.argv[1]))
assert isinstance(cfg.get('auths'), dict) and cfg['auths']
print('Docker config syntax valid')
PY
```

For GitOps only, after both nodes are Ready, supply the private GitHub
repository-read token interactively and record its installation steps.
Keep the file outside the repo/evidence and delete it after the Argo CD
repository Secret is created. The token is not written to shell history:

```bash
cd "$HOME/gitops-terraform-kubernetes-dr"
s="$HOME/recovery-evidence/$trial"
python3 experiments/full_cluster_scenario4/complete_full_cluster_trial.py step --evidence-dir "$s" --name install-argocd --execute -- sudo -n bash scripts/install-argocd.sh
umask 077
read -r -s -p 'GitHub repository-read token: ' repository_token; echo
printf '%s' "$repository_token" > "$HOME/recovery-control/repo-token"
unset repository_token
python3 experiments/full_cluster_scenario4/complete_full_cluster_trial.py step --evidence-dir "$s" --name repo-access --execute -- sudo -n bash scripts/prepare-argocd-repo.sh "$HOME/recovery-control/repo-token"
rm -f "$HOME/recovery-control/repo-token"
```

In both arms, run the pinned recovery. The baseline command below uses
`recover-baseline.sh`; replace it with `recover-gitops.sh` in the GitOps arm:

```bash
# New server; supply the actual private credential-file path, backup URI/hash
cd "$HOME/gitops-terraform-kubernetes-dr"
s="$HOME/recovery-evidence/$trial"
python3 experiments/full_cluster_scenario4/complete_full_cluster_trial.py step --evidence-dir "$s" --name nodes-ready --execute -- sudo -n k3s kubectl wait --for=condition=Ready nodes --all --timeout=300s
aws s3 cp "s3://$bucket/backups/$trial/backup-metadata.json" "$HOME/recovery-control/backup-metadata.json" --region eu-west-1
read -r backup_uri backup_hash < <(python3 - "$HOME/recovery-control/backup-metadata.json" <<'PY'
import json,sys
m=json.load(open(sys.argv[1]))
assert m['sqlite_integrity_verified'] and m['s3_download_verified'] and m['s3_version_id']
print(m['backup_uri'],m['backup_sha256'])
PY
)
# Baseline: recover-baseline.sh. GitOps: install-argocd.sh,
# prepare-argocd-repo.sh TOKEN_FILE, then recover-gitops.sh.
python3 experiments/full_cluster_scenario4/complete_full_cluster_trial.py step --evidence-dir "$s" --name restore-application --execute -- sudo -n bash scripts/recover-baseline.sh "$backup_uri" "$backup_hash" "$s/recovery-run" "$HOME/recovery-control/dockerconfig.json"
sudo chown -R ubuntu:ubuntu "$s/recovery-run"
```

The `dockerconfig.json` file must first be independently decrypted from
`backups/gitops-cluster-1m-pilot-03/recovery-prerequisite/ghcr-pull.enc`
using the passphrase you chose earlier. Validate it as Docker config JSON;
keep it outside the repository and evidence, mode 600. For GitOps, replace
the last command with `recover-gitops.sh` and record each Argo setup step.

## After verified recovery

Observer terminal (with the original repo still running):

```bash
cd /home/ubuntu/gitops-terraform-kubernetes-dr
trial=baseline-full-cluster-1m-pilot-04
python3 experiments/full_cluster_scenario4/complete_full_cluster_trial.py observer --trial-id "$trial" --evidence-dir "$HOME/recovery-evidence/$trial" --execute
```

New server terminal: download the old server evidence **after** recovery,
check that it has the expected trial ID, and capture new cluster state:

```bash
cd "$HOME/gitops-terraform-kubernetes-dr"
s="$HOME/recovery-evidence/$trial"
aws s3 cp "s3://$bucket/backups/$trial/server-evidence/" "$s/" --recursive --region eu-west-1 --only-show-errors
python3 experiments/full_cluster_scenario4/complete_full_cluster_trial.py server --trial-id "$trial" --evidence-dir "$s" --execute
```

Finally download server/observer/worker S3 archives to the laptop's large
folder, copy small JSON/log evidence separately to the repo, compare files
and review RTO, missing acknowledged writes, recovery-point gap, backup age,
configuration and post-recovery write/read. Keep all failed pilot evidence.
Only after one matched pair passes should you freeze formal IDs and run the
20-trial matrix. The formal finalizer requires all laptop and host evidence.

