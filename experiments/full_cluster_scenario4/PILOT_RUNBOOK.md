# Scenario 4: full-cluster replacement pilots

I use this checklist for the two matched 1 million record pilots. The first
run uses the baseline recovery path; the second uses GitOps. I will use the
same workload, backup timing, fault request, observer settings and recovery
steps in both. These are pilots, so their results will not be included in the
20 formal Scenario 4 trials.

- Baseline pilot: `baseline-full-cluster-1m-pilot-08`
- GitOps pilot: `gitops-full-cluster-1m-pilot-10`

The commands below show pilot 08. For pilot 10, change the trial ID in every
terminal. Keep a failed attempt and use a fresh ID for a retry. Never put a
token or passphrase in Git, chat, a command argument or an evidence file.

## Before starting

- The old server uses the Git checkout at
  `/home/ubuntu/gitops-terraform-kubernetes-dr-checkout`; the observer uses
  `/home/ubuntu/gitops-terraform-kubernetes-dr`. Check that both have the same
  commit and no tracked changes.
- Both hosts need the verified manifest at
  `$HOME/recovery-control/full-cluster-seeds/seed-1m-manifest.json`. The pinned
  seed has 1,000,000 records, SHA-256
  `cd395385b7a27a14c48fdffbf42669e7426973f0ab0bb2ad69e6c0eb8de0b617`,
  and S3 version `puOeVviGj.aTd6CByi6qgJmhSBd.0bfd`.
- Check the trial evidence paths and both S3 prefixes are empty. Check that
  the nodes, application, PVC, clock sync and observer are healthy.

## 1. Prepare the old server

In the old server checkout, stop Argo CD reconciliation before each pilot. The
coordinator resets the seed, makes the trial backup and publishes the
repository archive. It does not replace the cluster.

```bash
cd /home/ubuntu/gitops-terraform-kubernetes-dr-checkout
trial=baseline-full-cluster-1m-pilot-08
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

## 2. Start the observer

Run this on the observer while the old server is preparing the trial. Leave
the observer running during replacement; it records health probes and writes.

```bash
cd /home/ubuntu/gitops-terraform-kubernetes-dr
trial=baseline-full-cluster-1m-pilot-08
test ! -e "$HOME/recovery-evidence/$trial"
timedatectl show --property=NTPSynchronized --value
python3 experiments/full_cluster_scenario4/automate_full_cluster_trial.py --trial-id "$trial" --role observer --seed-manifest "$HOME/recovery-control/full-cluster-seeds/seed-1m-manifest.json" --execute
```

## 3. Replace the cluster from the laptop

First preview the laptop controller in PowerShell. The preview only shows
what it will do; it does not contact AWS or create a Terraform plan. With
`-Execute`, the controller checks the live observer and backup, builds the
plan, and stops unless only the server and worker will be replaced.

```powershell
Set-Location 'D:\Thesis\gitops-terraform-kubernetes-dr'
$trial = 'baseline-full-cluster-1m-pilot-08'
$large = "D:\Thesis\recovery-large-artifacts\full-cluster-scenario4\pilots\$trial"
& .\experiments\full_cluster_scenario4\control_full_cluster_trial.ps1 -TrialId $trial -EvidenceFolder $large
```

After checking the preview:

```powershell
& .\experiments\full_cluster_scenario4\control_full_cluster_trial.ps1 -TrialId $trial -EvidenceFolder $large -Execute
```

Keep this terminal open through Terraform apply. The controller's request
time is the fault reference; a request more than five seconds late fails the
attempt.

## 4. Recover on the new nodes

Use browser SSH on the replacement server and worker. On **each** node,
install `awscli` if necessary, then run this block to download and verify
the committed repository archive. This archive is a source copy, not a Git
checkout.

```bash
sudo apt-get update && sudo apt-get install -y awscli
trial=baseline-full-cluster-1m-pilot-08
bucket=thesis-dr-backups-853377042744-eu-west-1
mkdir -p "$HOME/recovery-control" "$HOME/gitops-terraform-kubernetes-dr" "$HOME/recovery-evidence/$trial"
aws s3 cp "s3://$bucket/backups/$trial/server-evidence/repository-archive.json" "$HOME/recovery-control/repository-archive.json" --region eu-west-1
aws s3 cp "s3://$bucket/backups/$trial/recovery-prerequisite/repository.tar.gz" "$HOME/recovery-control/repository.tar.gz" --region eu-west-1
python3 - "$HOME/recovery-control/repository.tar.gz" "$HOME/recovery-control/repository-archive.json" <<'PY'
import hashlib, json, sys
assert hashlib.sha256(open(sys.argv[1], 'rb').read()).hexdigest() == json.load(open(sys.argv[2]))['sha256']
PY
tar -xzf "$HOME/recovery-control/repository.tar.gz" -C "$HOME/gitops-terraform-kubernetes-dr"
cd "$HOME/gitops-terraform-kubernetes-dr"
```

Run these phases in order. On the **new server**, install k3s and publish an
encrypted join token:

```bash
python3 experiments/full_cluster_scenario4/run_replacement_recovery.py --trial-id "$trial" --role server --phase install --execute
```

On the **new worker**, use the new server's private IP from Terraform. Enter
the server's join-token passphrase when prompted:

```bash
python3 experiments/full_cluster_scenario4/run_replacement_recovery.py --trial-id "$trial" --role worker --phase install --server-ip NEW_SERVER_PRIVATE_IP --execute
```

Back on the **new server**, recover the app after the worker joins:

```bash
python3 experiments/full_cluster_scenario4/run_replacement_recovery.py --trial-id "$trial" --role server --phase recover --execute
```

Enter the registry passphrase interactively. GitOps recovery also asks for a
repository-read token. Record the manual download, credential, and launch
times in both pilots because they contribute to observed recovery time.

## 5. Finish and check the evidence

After recovery, finish the observer record on the **observer**:

```bash
cd /home/ubuntu/gitops-terraform-kubernetes-dr
trial=baseline-full-cluster-1m-pilot-08
python3 experiments/full_cluster_scenario4/complete_full_cluster_trial.py observer --trial-id "$trial" --evidence-dir "$HOME/recovery-evidence/$trial" --execute
```

Then download the old server evidence and finish on the **new server**:

```bash
cd "$HOME/gitops-terraform-kubernetes-dr"
trial=baseline-full-cluster-1m-pilot-08
bucket=thesis-dr-backups-853377042744-eu-west-1
s="$HOME/recovery-evidence/$trial"
aws s3 cp "s3://$bucket/backups/$trial/server-evidence/" "$s/" --recursive --region eu-west-1 --only-show-errors
python3 experiments/full_cluster_scenario4/complete_full_cluster_trial.py server --trial-id "$trial" --evidence-dir "$s" --execute
```

Save the laptop, server, worker, and observer evidence. Review recovery time,
missing acknowledged writes, recovery-point gap, backup age, configuration,
and a post-recovery write/read. Keep failed attempts. Before the next trial,
make a fresh Git checkout on the replacement server outside the extracted
archive and verify its commit.

If both 1m pilots pass with the same method, prepare the pinned 100k seed and
verify reset and backup without a fault in both approaches. Then freeze the
formal plan: five runs for each approach at 100k and five for each approach
at 1m. Use the existing finalizer and keep the large archives outside Git.
