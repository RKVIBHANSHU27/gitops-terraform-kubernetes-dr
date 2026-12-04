# Scenario 4: full-cluster replacement runbook

This checklist was used for the two matched 1 million record pilots of
full-cluster replacement: the first used the baseline recovery path and the
second the GitOps path. Both used the same workload, backup timing, fault
request, observer settings and recovery steps. Pilot results were not included
in the 20 formal Scenario 4 trials. The formal trials followed the same steps
with formal trial IDs.

- Baseline pilot: `baseline-full-cluster-1m-pilot-08-attempt03`
- GitOps pilot: `gitops-full-cluster-1m-pilot-10`

The commands below show the baseline pilot ID. For the GitOps pilot or a
formal trial, change the trial ID in every terminal. Keep a failed attempt and use a fresh ID for a retry. Never put a token or passphrase in Git, chat, a command argument or an evidence file.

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

The coordinator prepares node monitoring and a stopped Argo CD installation,
then resets the seed, makes the backup and publishes the recovery files. It
will ask for a repository read token if this cluster has no Argo CD secret.
It does not replace the cluster.

```bash
cd /home/ubuntu/gitops-terraform-kubernetes-dr-checkout
trial=baseline-full-cluster-1m-pilot-08-attempt03
test ! -e "$HOME/recovery-evidence/$trial"
python3 experiments/full_cluster_scenario4/automate_full_cluster_trial.py --trial-id "$trial" --role server --seed-manifest "$HOME/recovery-control/full-cluster-seeds/seed-1m-manifest.json" --execute
```

## 2. Start the observer

Run this on the observer while the old server is preparing the trial. Leave
the observer running during replacement; it records health probes and writes.

```bash
cd /home/ubuntu/gitops-terraform-kubernetes-dr
trial=baseline-full-cluster-1m-pilot-08-attempt03
test ! -e "$HOME/recovery-evidence/$trial"
timedatectl show --property=NTPSynchronized --value
python3 experiments/full_cluster_scenario4/automate_full_cluster_trial.py --trial-id "$trial" --role observer --seed-manifest "$HOME/recovery-control/full-cluster-seeds/seed-1m-manifest.json" --finish-on-recovery --execute
```

## 3. Replace the cluster from the laptop

Start the laptop operator while the old server and observer are working. It
waits for the live observer, backup and archive, then runs the existing
controller. That controller checks the Terraform plan and replaces only the
server and worker at the scheduled time. Keep PowerShell open.

```powershell
Set-Location 'D:\Thesis\gitops-terraform-kubernetes-dr'
$trial = 'baseline-full-cluster-1m-pilot-08-attempt03'
$large = "D:\Thesis\recovery-large-artifacts\full-cluster-scenario4\pilots\$trial"
& .\experiments\full_cluster_scenario4\operate_full_cluster_trial.ps1 -TrialId $trial -EvidenceFolder $large -Execute
```

The controller's request time is the fault reference. A request more than
five seconds late fails the attempt.

## 4. Start recovery on the new nodes

On each fresh node, install the pinned AWS CLI v2 first. The Ubuntu package
command did not work during the pilots.

```bash
sudo apt-get update && sudo apt-get install -y ca-certificates curl unzip
curl -fsSL https://awscli.amazonaws.com/awscli-exe-linux-x86_64-2.37.9.zip -o /tmp/scenario4-aws.zip
unzip -q /tmp/scenario4-aws.zip -d /tmp/scenario4-aws
sudo /tmp/scenario4-aws/aws/install
aws --version
```

On the **new server**, download the small start script and launch it once.
It verifies the repository archive, installs k3s, publishes the encrypted
join token, waits for the worker, restores the app and completes server
evidence. Enter passphrases when prompted.

```bash
trial=baseline-full-cluster-1m-pilot-08-attempt03
mkdir -p "$HOME/recovery-control"
aws s3 cp "s3://thesis-dr-backups-853377042744-eu-west-1/backups/$trial/recovery-prerequisite/start_fresh_node.sh" "$HOME/recovery-control/start_fresh_node.sh" --region eu-west-1
bash "$HOME/recovery-control/start_fresh_node.sh" "$trial" server
```

Once the server reports that it is waiting for the worker, run the same
setup and download on the **new worker**. Use the new server private IP from
the laptop Terraform output and enter the join-token passphrase.

```bash
trial=baseline-full-cluster-1m-pilot-08-attempt03
server_ip=REPLACE_WITH_NEW_SERVER_PRIVATE_IP
mkdir -p "$HOME/recovery-control"
aws s3 cp "s3://thesis-dr-backups-853377042744-eu-west-1/backups/$trial/recovery-prerequisite/start_fresh_node.sh" "$HOME/recovery-control/start_fresh_node.sh" --region eu-west-1
bash "$HOME/recovery-control/start_fresh_node.sh" "$trial" worker "$server_ip"
```

Keep both terminals open until the scripts finish. The observer finishes its
write/read check and archive when it measures recovery.

## 5. Review and continue

Keep laptop, server, worker and observer evidence, including stopped attempts.
Check recovery time, acknowledged write loss, backup age, recovery-point gap
and configuration. A stopped attempt needs a fresh ID; do not rerun its
recovery steps. Before the next trial, make a fresh Git checkout on the
replacement server outside the extracted archive and verify its commit.

After the matched 1m pilots passed, the frozen 100k seed was prepared and
verified in both approaches without a fault. Five formal trials were then run
per approach at each dataset size. Large archives were kept outside Git.