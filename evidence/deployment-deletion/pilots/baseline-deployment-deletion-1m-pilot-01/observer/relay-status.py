import csv
import io
import json
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

trial = Path("/home/ubuntu/recovery-evidence/baseline-deployment-deletion-1m-pilot-01")
destination = (
    "s3://thesis-dr-backups-853377042744-eu-west-1/"
    "backups/observer/baseline-deployment-deletion-1m-pilot-01/control-state.json"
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
        "trial_id": "baseline-deployment-deletion-1m-pilot-01",
        "published_at_utc": datetime.now(timezone.utc).isoformat(),
        "observer_active": active("thesis-baseline-deployment-deletion-1m-pilot-01-observer"),
        "writer_active": active("thesis-baseline-deployment-deletion-1m-pilot-01-writer"),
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
