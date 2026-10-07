# Week 3: application persistence and S3 restore

## Verified outcome

On 7 October 2026, the application successfully ran using a fresh persistent
volume populated from the S3 backup. All 600 API records exactly matched the
backup and the original laptop snapshot, including id, client_ref, value and
stored_at. This is a functional backup-and-restore test. No formal RTO/RPO
measurement or Terraform-versus-GitOps comparison was collected.

## Environment

- AWS region: eu-west-1; laptop AWS CLI profile: thesis-dr.
- Server: i-0637e1392b574e232, k3s-server-1, private IP 172.31.43.51.
- Worker: i-0e44f973bd6d7e030, k3s-worker-1, private IP 172.31.34.211.
- k3s version: v1.36.5+k3s1 on both nodes.
- Namespace: thesis-dr; Deployment and Service: dr-test-app.
- Application image: ghcr.io/rkvibhanshu27/dr-test-app@sha256:ddef342bb8acfabeca55dbc3f523a02885ad36ee629b1981b0241c81840428a8
- Original PVC: dr-test-data (retained).
- Active restored PVC: dr-test-data-restored, local-path, requested capacity 1Gi.
- Database: /data/records.sqlite3 in the application container.
- Service: ClusterIP 10.43.188.206:8080; external NodePort 30080.
- EC2 public IPs can change after stop/start. The app firewall allows a single
  laptop public IPv4 address, configured in terraform/app-access.auto.tfvars.
- The server uses thesis-dr-backup-role via thesis-dr-backup-profile for S3
  upload/download. The private GHCR image uses the ghcr-pull Kubernetes secret.

Terraform provisions the EC2 instances, networking rules, S3 bucket and server
backup role/profile. k3s installation, the registry secret, application deployment
and this restore were performed manually. Their automated recovery is pending.

## Backup and evidence

Bucket: thesis-dr-backups-853377042744-eu-west-1

Backup key: backups/setup-600/records-backup.sqlite3

Backup size: 65536 bytes (64 KiB).

Verified SHA-256:

```text
a0349defa98018c6bbf4018b6e1bc6f47a66a6743b90b744050d0c6c382c4204
```

The bucket has public access blocked, S3-managed AES256 encryption and versioning.
The snapshot was uploaded on 6 October 2026 at 00:03:50 UTC; this upload time is
not the database snapshot time. The local-path volume is on the worker's disk,
not replicated storage. S3 supplies an off-node copy in the same AWS region.

Laptop evidence:

- evidence/setup-600/initial-records.json: initial observed records.
- evidence/setup-600/acknowledged-writes.jsonl: 598 acknowledged writes; the first
  two records were created manually and do not have entries in this ledger.
- evidence/setup-600/verified-records.json: the original 600-record snapshot.
- evidence/restore-600/recovered-records.json: records read from the recovered app.
- evidence/restore-600/restore-verification.json: comparison against the backup.
- evidence/restore-600/comparison.json: comparison against the laptop snapshot.

The server evidence files were transferred through
backups/setup-600/restore-evidence/ in S3.

## Deployment manifests

kubernetes/app.yaml describes the current application using dr-test-data-restored.
The repository previously contained an unused template with a placeholder image;
this file replaces that template. Applying the current manifest does not restore
SQLite data by itself. In a fresh environment, restore the database before
starting the application, otherwise it initializes an empty database.

kubernetes/restore.yaml records the helper pod and destination PVC used in this
test. The helper was deleted after the database was copied and verified. Do not
reapply it as part of normal application deployment.

The original PVC remains available but is not used by the active application.
The historical ~/app.yaml on the server may still point to the original PVC;
use the reviewed repository manifest for future deployment.

## Procedure used

The following commands run on the Ubuntu EC2 server unless explicitly marked
Windows PowerShell. They document the completed test; do not repeat the copy into
the active database. To repeat independently, use a new PVC name consistently in
the restore manifest and deployment, and a separate evidence directory.

Prerequisites: both nodes Ready; namespace thesis-dr and secret ghcr-pull exist;
AWS CLI installed on the server; server IAM role attached; application has 600
setup records; manifests are available on the server. Secret values are not
stored in Git. For these commands the server manifests were ~/restore.yaml and
~/app.yaml, created from the corresponding reviewed configurations.

### 1. Create a consistent SQLite snapshot

```bash
sudo k3s kubectl -n thesis-dr exec -i deployment/dr-test-app -- python - <<'PYTHON'
import sqlite3
from contextlib import closing
with closing(sqlite3.connect('file:/data/records.sqlite3?mode=ro', uri=True)) as source:
    with closing(sqlite3.connect('/tmp/records-backup.sqlite3')) as backup:
        source.backup(backup)
        if backup.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
            raise RuntimeError('Backup integrity check failed')
        print(backup.execute('SELECT COUNT(*), MAX(id) FROM records').fetchone())
PYTHON
mkdir -p ~/backups
sudo k3s kubectl -n thesis-dr exec deployment/dr-test-app -- cat /tmp/records-backup.sqlite3 > ~/backups/records-backup.sqlite3
sha256sum ~/backups/records-backup.sqlite3
```

The completed snapshot contained 600 records and latest ID 600. For future tests,
use a new backup filename/object key so this evidence snapshot remains identifiable.

### 2. Upload and download through S3

```bash
aws s3 cp ~/backups/records-backup.sqlite3 s3://thesis-dr-backups-853377042744-eu-west-1/backups/setup-600/records-backup.sqlite3 --region eu-west-1
mkdir -p ~/restore-check
aws s3 cp s3://thesis-dr-backups-853377042744-eu-west-1/backups/setup-600/records-backup.sqlite3 ~/restore-check/records-backup.sqlite3 --region eu-west-1
sha256sum ~/backups/records-backup.sqlite3 ~/restore-check/records-backup.sqlite3
```

Both hashes matched the SHA-256 above. A hash match verifies file transfer; it does
not by itself prove that the application can run from the backup.

### 3. Prepare an unused destination volume and copy the snapshot

```bash
sudo k3s kubectl apply -f ~/restore.yaml
sudo k3s kubectl -n thesis-dr wait --for=condition=Ready pod/dr-restore-helper --timeout=180s
sudo k3s kubectl -n thesis-dr exec -i dr-restore-helper -- python -c "import sys; f=open('/data/records.sqlite3','xb'); f.write(sys.stdin.buffer.read()); f.close()" < ~/restore-check/records-backup.sqlite3
```

The exclusive-create mode xb fails if the destination file already exists.
Do not change it to overwrite a database used by the running application.

```bash
sudo k3s kubectl -n thesis-dr exec -i dr-restore-helper -- python - <<'PYTHON'
import hashlib
import sqlite3
from pathlib import Path
from contextlib import closing
path = Path('/data/records.sqlite3')
expected_hash = 'a0349defa98018c6bbf4018b6e1bc6f47a66a6743b90b744050d0c6c382c4204'
if hashlib.sha256(path.read_bytes()).hexdigest() != expected_hash:
    raise RuntimeError('Checksum mismatch')
with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
    if db.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
        raise RuntimeError('Integrity check failed')
    rows = db.execute('SELECT id, client_ref, value FROM records ORDER BY id').fetchall()
if rows != [(n, f'setup-{n:03d}', f'Record {n}') for n in range(1, 601)]:
    raise RuntimeError('Recovered records differ')
print('PASS: checksum, database integrity and all 600 records verified')
PYTHON
```

### 4. Switch the application after verification passes

```bash
sudo k3s kubectl -n thesis-dr delete pod dr-restore-helper --wait=true
sudo k3s kubectl -n thesis-dr patch deployment dr-test-app --type=strategic -p '{"spec":{"template":{"spec":{"volumes":[{"name":"data","persistentVolumeClaim":{"claimName":"dr-test-data-restored"}}]}}}}'
sudo k3s kubectl -n thesis-dr rollout status deployment/dr-test-app --timeout=180s
sudo k3s kubectl -n thesis-dr get deployment dr-test-app -o jsonpath='{.spec.template.spec.volumes[?(@.name=="data")].persistentVolumeClaim.claimName}{"\n"}'
curl --max-time 10 -fsS http://10.43.188.206:8080/healthz
curl --max-time 10 -fsS http://10.43.188.206:8080/status
```

Observed: active PVC dr-test-data-restored, health ok, count 600, latest_id 600.
The Recreate deployment strategy stops the old application pod during the switch.

### 5. Compare full API records with the downloaded backup

```bash
python3 - <<'PYTHON'
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import urlopen
backup = Path.home() / 'restore-check/records-backup.sqlite3'
evidence = Path.home() / 'restore-check/evidence'
evidence.mkdir(parents=True, exist_ok=True)
with closing(sqlite3.connect(backup.as_uri() + '?mode=ro', uri=True)) as db:
    db.row_factory = sqlite3.Row
    expected = [dict(row) for row in db.execute(
        'SELECT id, client_ref, value, stored_at FROM records ORDER BY id')]
with urlopen('http://10.43.188.206:8080/records', timeout=10) as response:
    recovered = json.load(response)['records']
if len(expected) != 600 or recovered != expected:
    raise RuntimeError('Recovered API data differs from the backup')
(evidence / 'recovered-records.json').write_text(
    json.dumps({'records': recovered}, indent=2), encoding='utf-8')
result = {
    'verified_at_utc': datetime.now(timezone.utc).isoformat(),
    'records_verified': len(recovered),
    'fields_checked': ['id', 'client_ref', 'value', 'stored_at'],
    'matches_downloaded_backup': True
}
(evidence / 'restore-verification.json').write_text(
    json.dumps(result, indent=2), encoding='utf-8')
print('PASS: all 600 API records exactly match the downloaded backup')
PYTHON
aws s3 cp ~/restore-check/evidence/ s3://thesis-dr-backups-853377042744-eu-west-1/backups/setup-600/restore-evidence/ --recursive --region eu-west-1
```

### 6. Preserve evidence and compare with the original laptop snapshot

Windows PowerShell, from the repository root:

```powershell
aws s3 cp s3://thesis-dr-backups-853377042744-eu-west-1/backups/setup-600/restore-evidence/ .\evidence\restore-600\ --recursive --profile thesis-dr --region eu-west-1
@'
import json
from pathlib import Path
from datetime import datetime, timezone
original = json.loads(Path('evidence/setup-600/verified-records.json').read_text(encoding='utf-8-sig'))['records']
recovered = json.loads(Path('evidence/restore-600/recovered-records.json').read_text(encoding='utf-8-sig'))['records']
if len(original) != 600 or original != recovered:
    raise SystemExit('FAIL: recovered records differ from original evidence')
result = {
    'verified_at_utc': datetime.now(timezone.utc).isoformat(),
    'original_records': len(original),
    'recovered_records': len(recovered),
    'exact_match': True
}
Path('evidence/restore-600/comparison.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
print('PASS: all 600 recovered records match the original laptop evidence.')
'@ | python -
```

The user observed this PASS result. The evidence files, rather than this narrative
alone, are the record of the verification.

## Interpretation and remaining work

- Two initial records survived an application pod replacement. Later, the
  application reported count 600 and latest ID 600 after EC2 stop/start.
- This restore used a fresh volume on the existing worker; no EC2 node or original
  database was destroyed. It does not demonstrate infrastructure reconstruction,
  control-plane recovery, HA or recovery from an AWS regional outage.
- Zero record differences in this static-dataset check are not a measured RPO
  result for an ongoing write workload. Formal RTO/RPO trials remain pending.
- The backup was manual. An automated backup schedule and retention policy have
  not been implemented. S3 versioning alone is not a retention schedule.
- Keep the same backup/data-restoration conditions for both future approaches.
- Monitoring, the automated Terraform-only recovery procedure, and ArgoCD/GitOps
  recovery remain pending under the agreed Week 4 working priorities.
- Save reviewed configuration and synthetic evidence in Git. Exclude credentials,
  Terraform state, local tfvars and raw database files. Commit .terraform.lock.hcl.
- The supervisor's weekly plan document has not been changed.
