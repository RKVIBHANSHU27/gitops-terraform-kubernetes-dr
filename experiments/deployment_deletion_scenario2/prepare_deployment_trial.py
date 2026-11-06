"""Prepare new per-trial Deployment-deletion workflow files; never inject faults.

Preview is the default. Run prepare independently on server and observer.
The generated scripts require a verified seed and preflight before starting.
"""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
import deployment_trial_control as control

# Template: wait for the writer timestamp, then schedule the backup.
WAIT_AND_BACKUP_SH = r'''#!/usr/bin/env bash
set -euo pipefail

repo=/home/ubuntu/gitops-terraform-kubernetes-dr
trial_dir=/home/ubuntu/recovery-evidence/@@TRIAL@@
bucket=thesis-dr-backups-853377042744-eu-west-1
key=backups/observer/@@TRIAL@@/writer-start.json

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
    "s3://$bucket/backups/@@TRIAL@@" \
    "$trial_dir/backup"
'''

# Template: fetch the verified backup and start the observer.
WAIT_AND_MEASURE_SH = r'''#!/usr/bin/env bash
set -euo pipefail

repo=/home/ubuntu/gitops-terraform-kubernetes-dr
trial_dir=/home/ubuntu/recovery-evidence/@@TRIAL@@
bucket=thesis-dr-backups-853377042744-eu-west-1
prefix=backups/@@TRIAL@@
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

if data.get("backup_uri") != "s3://thesis-dr-backups-853377042744-eu-west-1/backups/@@TRIAL@@/records-backup.sqlite3":
    raise SystemExit("Wrong trial backup URI.")
if data.get("backup_records", 0) <= 1_000_000:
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
    --max-seconds 900
'''

# Template: relay observer status through S3 and stop the completed writer.
RELAY_STATUS_PY = r'''import csv
import io
import json
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

trial = Path("/home/ubuntu/recovery-evidence/@@TRIAL@@")
destination = (
    "s3://thesis-dr-backups-853377042744-eu-west-1/"
    "backups/observer/@@TRIAL@@/control-state.json"
)

def read_json(path):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return None

def active(unit):
    return subprocess.run(
        ["systemctl", "is-active", "--quiet", unit],
        check=False
    ).returncode == 0

def complete_lines(path):
    try:
        lines = path.read_text().splitlines(keepends=True)
    except FileNotFoundError:
        return []
    return [line for line in lines if line.endswith("\n")]

print("Relaying observer readiness and health-probe results.", flush=True)
deadline = time.monotonic() + 1800

while time.monotonic() < deadline:
    probes = [
        json.loads(line)
        for line in complete_lines(trial / "measurement/probes.jsonl")
    ]
    health_probes = [
        row for row in probes
        if row.get("event") in ("healthy", "unhealthy")
    ]
    failures = [
        row for row in health_probes
        if row["event"] == "unhealthy"
    ]

    csv_text = "".join(complete_lines(trial / "acknowledgements.csv"))
    acknowledgements = list(csv.DictReader(io.StringIO(csv_text)))
    timing = read_json(trial / "measurement/timing.json")

    state = {
        "trial_id": "@@TRIAL@@",
        "published_at_utc": datetime.now(timezone.utc).isoformat(),
        "observer_active": active("thesis-@@TRIAL@@-observer"),
        "writer_active": active("thesis-@@TRIAL@@-writer"),
        "ready": read_json(trial / "measurement/ready.json"),
        "last_probe": health_probes[-1] if health_probes else None,
        "first_failure": failures[0] if failures else None,
        "latest_ack_at": (
            acknowledgements[-1]["ack_at"] if acknowledgements else None
        ),
        "timing": timing,
    }

    temporary = trial / "control-state.tmp"
    temporary.write_text(json.dumps(state, indent=2))
    temporary.replace(trial / "control-state.json")

    if timing:
        (trial / "writer.stop").touch()

    subprocess.run([
        "aws", "s3", "cp", str(trial / "control-state.json"),
        destination, "--region", "eu-west-1", "--only-show-errors"
    ], check=True, timeout=30)

    if timing:
        (trial / "writer.stop").touch()
        print("Observer finished; writer stop requested.", flush=True)
        break

    time.sleep(5)
else:
    (trial / "writer.stop").touch()
    raise SystemExit("Relay deadline reached; writer stop requested.")
'''

# Build the command for a separate systemd unit.
def unit_start(trial_id, role, command):
    return (f'sudo systemd-run --unit=thesis-{trial_id}-{role} '
            f'--uid=ubuntu --property=Type=exec {command}\n')


# Build scripts for this trial and host role; do not execute them.
def scripts(trial_id, role):
    control.configure(trial_id, trial_id.split("-", 1)[0])
    trial = control.TRIAL
    repo = control.REPO
    result = {}
    # Prepare only the scripts needed on this host.
    if role == "server":
        result["wait-and-backup.sh"] = WAIT_AND_BACKUP_SH
        controller = (f'/usr/bin/python3 -u {repo}/experiments/deployment_deletion_scenario2/deployment_trial_control.py '
                      f'--trial-id {trial_id} --approach {control.APPROACH} --arm')
        result["start-server.sh"] = (
            '#!/usr/bin/env bash\nset -euo pipefail\n'
            f'test -f "{trial}/seed-verification.json"\n'
            + unit_start(trial_id, "backup", f'/bin/bash {trial}/wait-and-backup.sh')
            + unit_start(trial_id, "control", controller))
    else:
        result["wait-and-measure.sh"] = WAIT_AND_MEASURE_SH
        result["relay-status.py"] = RELAY_STATUS_PY
        result["start-observer.sh"] = (
            '#!/usr/bin/env bash\nset -euo pipefail\n'
            + unit_start(trial_id, "observer", f'/bin/bash {trial}/wait-and-measure.sh')
            + unit_start(trial_id, "relay", f'/usr/bin/python3 -u {trial}/relay-status.py'))
        result["start-writer.sh"] = WRITER_SH
    return {name: text.replace("@@TRIAL@@", trial_id) for name, text in result.items()}


# Template: start continuous writes and publish their start timestamp.
WRITER_SH = r'''#!/usr/bin/env bash
set -euo pipefail
trial_dir=/home/ubuntu/recovery-evidence/@@TRIAL@@
repo=/home/ubuntu/gitops-terraform-kubernetes-dr
unit=thesis-@@TRIAL@@-writer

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
    --interval 1 --duration 1200 --timeout 5 \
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
    --key backups/observer/@@TRIAL@@/writer-start.json \
    --body "$trial_dir/writer-start.json" --if-none-match '*' \
    --region eu-west-1 > "$trial_dir/writer-start-upload.json"; then
    touch "$trial_dir/writer.stop"
    echo "Start handoff failed; writer stop requested. Inspect evidence before continuing."
    exit 1
fi
echo "Writer started; timestamp delivered to the server."
cat "$trial_dir/writer-start.json"
'''


# Preview or create the files for one trial and host role.
def main():
    # Read command-line options for this operation.
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trial-id", required=True)
    parser.add_argument("--approach", choices=("baseline", "gitops"), required=True)
    parser.add_argument("--role", choices=("server", "observer"), required=True)
    parser.add_argument("--prepare", action="store_true")
    args = parser.parse_args()
    try:
        control.configure(args.trial_id, args.approach)
    except ValueError as exc:
        parser.error(str(exc))
    prepared = scripts(args.trial_id, args.role)
    # Record the shared seed, timing settings and generated filenames.
    plan = {
        "trial_id": args.trial_id, "approach": args.approach, "role": args.role,
        "seed_records": control.SEED_RECORDS, "seed_sha256": control.SEED_SHA256,
        "application_revision": control.REVISION,
        "backup_delay_seconds": 60, "fault_after_snapshot_seconds": 300,
        "max_fault_lateness_seconds": 5,
        "observer_interval_seconds": 0.5, "observer_timeout_seconds": 5,
        "healthy_probes_required": 3, "observer_max_seconds": 900,
        "writer_interval_seconds": 1, "writer_max_seconds": 1200,
        "files": sorted(prepared), "directory": str(control.TRIAL),
        "prepared_at_utc": datetime.now(timezone.utc).isoformat(),
        "note": "Preparation only. Seed reset/verification and live preflight must precede start scripts."
    }
    # Show the planned files without creating or running them.
    if not args.prepare:
        print("PREVIEW only: no files created, no services started, no fault injected.")
        print(json.dumps(plan, indent=2))
        return 0
    # Refuse an existing folder to protect earlier trial evidence.
    control.TRIAL.mkdir(parents=True, exist_ok=False)
    with (control.TRIAL / "trial.json").open("x") as file:
        json.dump(plan, file, indent=2)
    # Create each generated script without overwriting an existing file.
    for name, text in prepared.items():
        with (control.TRIAL / name).open("x", encoding="utf-8", newline="\n") as file:
            file.write(text)
    print(f"Prepared: {control.TRIAL}. No services started; no fault injected.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

