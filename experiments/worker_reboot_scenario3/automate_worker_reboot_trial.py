#!/usr/bin/env python3
"""Coordinate ONE baseline worker-reboot trial on the server and observer.

Run one --execute process per host, with the same fresh trial ID. Preview is
the default. This program prepares the existing pilot helpers, resets and
verifies the seed, starts the backup, observer, relay and writer, then watches
for the measurement. It NEVER requests a reboot, restores data after a fault,
finalizes evidence, or starts a second trial. The separate laptop control file
requests the reboot only after its own live readiness checks.

An interrupted attempt keeps its evidence. Give any retry a new attempt ID.
"""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.request import urlopen

from prepare_worker_reboot_trial import prepare, trial_id, SEED


REPO = Path("/home/ubuntu/gitops-terraform-kubernetes-dr")
BUCKET = "thesis-dr-backups-853377042744-eu-west-1"
REGION = "eu-west-1"


def run(*args, capture=False):
    """Run one existing command and stop this role if it fails."""
    result = subprocess.run(args, cwd=REPO, check=True, text=True,
                            stdout=subprocess.PIPE if capture else None)
    return result.stdout.strip() if capture else None


def unit_active(trial, role):
    unit = f"thesis-{trial}-{role}.service"
    return subprocess.run(["systemctl", "is-active", "--quiet", unit],
                          check=False).returncode == 0


def s3_key(trial, phase):
    return f"backups/observer/{trial}/automation/{phase}.json"


def require_fresh_attempt(trial, role):
    """Refuse old evidence, allowing the server's seed proof on the observer."""
    prefixes = ((f"backups/{trial}/", f"backups/observer/{trial}/",
                 f"backups/before-reset/{trial}/") if role == "server"
                else (f"backups/observer/{trial}/",))
    for prefix in prefixes:
        raw = run("aws", "s3api", "list-objects-v2", "--bucket", BUCKET,
                  "--prefix", prefix, "--max-keys", "1", "--region", REGION,
                  "--output", "json", capture=True)
        if json.loads(raw).get("KeyCount", 0):
            raise RuntimeError(f"S3 evidence already exists under {prefix}; use a fresh ID")


def publish(trial, phase, directory):
    """Write one local marker and publish it without replacing any S3 object."""
    path = directory / f"automation-{phase}.json"
    with path.open("x", encoding="utf-8") as stream:
        json.dump({"trial_id": trial, "phase": phase,
                   "at_utc": datetime.now(timezone.utc).isoformat()}, stream)
        stream.write("\n")
    run("aws", "s3api", "put-object", "--bucket", BUCKET,
        "--key", s3_key(trial, phase), "--body", str(path),
        "--if-none-match", "*", "--region", REGION)


def wait_marker(trial, phase, directory, timeout=1800):
    """Accept only this trial's fresh marker from the other host."""
    target = directory / f"automation-{phase}.json"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        partial = Path(str(target) + ".partial")
        result = subprocess.run(
            ["aws", "s3api", "get-object", "--bucket", BUCKET,
             "--key", s3_key(trial, phase), "--region", REGION, str(partial)],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        if result.returncode == 0:
            marker = json.loads(partial.read_text(encoding="utf-8"))
            prepared = json.loads((directory / "trial.json").read_text(encoding="utf-8"))
            when = datetime.fromisoformat(marker["at_utc"])
            started = datetime.fromisoformat(prepared["prepared_at_utc"])
            if (marker.get("trial_id") != trial or marker.get("phase") != phase
                    or when.tzinfo is None or when < started
                    or when > datetime.now(timezone.utc)):
                raise RuntimeError(f"Wrong, stale or future {phase} marker")
            partial.replace(target)
            return
        if "NoSuchKey" not in result.stderr and "404" not in result.stderr:
            raise RuntimeError(f"Cannot read {phase} marker: {result.stderr.strip()}")
        time.sleep(2)
    raise RuntimeError(f"Timed out waiting for {phase}; preserve this attempt")


def check_seed(path):
    proof = json.loads(path.read_text(encoding="utf-8"))
    if not (proof.get("backup_sha256") == SEED
            and proof.get("backup_records") == 1_000_000
            and proof.get("application_records") == 1_000_000
            and proof.get("additional_records") == 0
            and proof.get("backup_records_verified") is True):
        raise RuntimeError("The frozen one-million-record seed was not verified")


def live_observer_checks():
    """Check the post-reset app route and monitoring before any writes."""
    url = (Path.home() / "recovery-control/app-url.txt").read_text().strip()
    if not re.fullmatch(r"http://(?:[0-9]{1,3}\.){3}[0-9]{1,3}:30080", url):
        raise RuntimeError("Unexpected application URL")
    for endpoint, expected in (("/healthz", {"status": "ok"}),
                               ("/status", {"count": 1_000_000,
                                            "latest_id": 1_000_000})):
        with urlopen(url + endpoint, timeout=10) as response:
            if response.status != 200 or json.load(response) != expected:
                raise RuntimeError(f"Application {endpoint} does not match seed readiness")
    with urlopen("http://127.0.0.1:9090/-/ready", timeout=10) as response:
        if response.status != 200:
            raise RuntimeError("Prometheus is not ready")
    with urlopen("http://127.0.0.1:9090/api/v1/query?query=up", timeout=10) as response:
        rows = json.load(response)["data"]["result"]
    up = {row["metric"].get("job") for row in rows if row["value"][1] == "1"}
    if not {"prometheus", "application-health"} <= up:
        raise RuntimeError("Prometheus or application health target is down")
    node_roles = {row["metric"].get("role") for row in rows
                  if row["metric"].get("job") == "node-resources"
                  and row["value"][1] == "1"}
    if not {"server", "worker"} <= node_roles:
        raise RuntimeError("A node monitoring target is down")
    with urlopen("http://127.0.0.1:9090/api/v1/query?query=probe_success",
                 timeout=10) as response:
        probes = json.load(response)["data"]["result"]
    if not any(row["metric"].get("instance") == url + "/healthz"
               and row["value"][1] == "1" for row in probes):
        raise RuntimeError("The application blackbox probe is down")


def start_unit(trial, role, command):
    """Use the pilot's transient service names and leave logs in journald."""
    if unit_active(trial, role):
        raise RuntimeError(f"{role} unit already active; preserve this attempt")
    run("sudo", "-n", "systemd-run", "--unit", f"thesis-{trial}-{role}",
        "--uid=ubuntu", "--property=Type=exec", *command)
    if not unit_active(trial, role):
        raise RuntimeError(f"{role} unit did not stay active; inspect its journal")


def wait_verified_backup(trial, directory):
    """Read the root-owned backup metadata only after its service finishes."""
    deadline = time.monotonic() + 900
    metadata = directory / "backup/backup-metadata.json"
    while time.monotonic() < deadline:
        if unit_active(trial, "backup"):
            time.sleep(2)
            continue
        # backup-data.sh creates backup/ as root:root 700. Do not call
        # Path.exists or read_text here as the ubuntu coordinator.
        try:
            record = json.loads(run("sudo", "-n", "cat", str(metadata), capture=True))
        except subprocess.CalledProcessError as exc:
            raise RuntimeError("Backup unit stopped without readable metadata") from exc
        if (record.get("backup_uri") !=
                f"s3://{BUCKET}/backups/{trial}/records-backup.sqlite3"
                or record.get("backup_records", 0) <= 1_000_000
                or record.get("sqlite_integrity_verified") is not True
                or record.get("s3_download_verified") is not True
                or not record.get("s3_version_id")):
            raise RuntimeError("Trial backup metadata did not verify")
        return
    raise RuntimeError("Backup metadata did not arrive; preserve this attempt")


def server(trial):
    # Check the target host and unused ID before the reset can modify data.
    if not Path("/etc/rancher/k3s/k3s.yaml").is_file():
        raise RuntimeError("Run the server role on the k3s server")
    directory = Path.home() / "recovery-evidence" / trial
    if directory.exists():
        raise RuntimeError(f"Existing attempt: {directory}")
    require_fresh_attempt(trial, "server")
    prepare(trial, "server")

    # The existing reset backs up current data and verifies the frozen seed.
    run("bash", "scripts/reset-service-dataset.sh", trial, "--execute")
    proof = directory / "seed-verification.json"
    check_seed(proof)
    run("aws", "s3api", "put-object", "--bucket", BUCKET,
        "--key", f"backups/{trial}/seed-verification.json",
        "--body", str(proof), "--if-none-match", "*", "--region", REGION)
    print("Seed verified; waiting for the observer services.", flush=True)

    # Arm the backup helper before the writer supplies its start timestamp.
    wait_marker(trial, "observer-started", directory)
    start_unit(trial, "backup", ("/bin/bash", str(directory / "wait-and-backup.sh")))
    publish(trial, "server-armed", directory)
    print("Backup service armed; observer may start the writer.", flush=True)

    # The backup helper schedules its snapshot 60 s after writer start.
    # The laptop alone checks the verified backup before scheduling a reboot.
    wait_verified_backup(trial, directory)
    print("Backup verified. Check live observer status, then run the"
          " separate laptop control file before the fault deadline.", flush=True)


def observer(trial):
    # Keep the observer role off the k3s server and use a fresh trial ID.
    if Path("/etc/rancher/k3s/k3s.yaml").exists():
        raise RuntimeError("Run the observer role on the independent observer")
    directory = Path.home() / "recovery-evidence" / trial
    if directory.exists():
        raise RuntimeError(f"Existing attempt: {directory}")
    require_fresh_attempt(trial, "observer")
    prepare(trial, "observer")

    # The server publishes its complete seed proof before observer services.
    print("Waiting for the server's seed proof.", flush=True)
    proof = directory / "seed-verification.json"
    deadline = time.monotonic() + 1800
    while time.monotonic() < deadline:
        partial = Path(str(proof) + ".partial")
        result = subprocess.run(
            ["aws", "s3api", "get-object", "--bucket", BUCKET,
             "--key", f"backups/{trial}/seed-verification.json",
             "--region", REGION, str(partial)],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        if result.returncode == 0:
            check_seed(partial)
            partial.replace(proof)
            break
        if "NoSuchKey" not in result.stderr and "404" not in result.stderr:
            raise RuntimeError(f"Seed proof lookup failed: {result.stderr.strip()}")
        time.sleep(2)
    else:
        raise RuntimeError("Seed proof timed out; no writer was started")

    # Start the independent measurement and readiness relay before writes.
    if run("timedatectl", "show", "--property=NTPSynchronized", "--value",
           capture=True) != "yes":
        raise RuntimeError("Observer clock is not synchronized")
    live_observer_checks()
    start_unit(trial, "observer", ("/bin/bash", str(directory / "wait-and-measure.sh")))
    start_unit(trial, "relay", ("/usr/bin/python3", "-u", str(directory / "relay-status.py")))
    publish(trial, "observer-started", directory)
    wait_marker(trial, "server-armed", directory)
    if not unit_active(trial, "observer") or not unit_active(trial, "relay"):
        raise RuntimeError("Observer or relay stopped before writer start")
    run("bash", str(directory / "start-writer.sh"))
    print("Writer started. Wait for verified backup and live readiness before"
          " the laptop reboot step.", flush=True)

    # Give one screenshot cue and report the result without changing recovery.
    deadline = time.monotonic() + 1500
    announced = False
    while time.monotonic() < deadline:
        timing = directory / "measurement/timing.json"
        if timing.exists():
            outcome = json.loads(timing.read_text(encoding="utf-8")).get("outcome")
            print(f"Measurement finished: {outcome}. Complete the pilot-style"
                  " post-recovery checks and archive evidence.", flush=True)
            return
        state = directory / "control-state.json"
        if not announced and state.exists():
            try:
                current = json.loads(state.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                current = {}
            if (current.get("ready") and current.get("writer_active")
                    and current.get("last_probe", {}).get("event") == "healthy"
                    and not current.get("first_failure")):
                print("PRE-FAULT SCREENSHOT CUE: capture the healthy observer"
                      " and server state in your report document.", flush=True)
                announced = True
        if not unit_active(trial, "observer") or not unit_active(trial, "relay"):
            raise RuntimeError("Observer or relay stopped before a measurement result")
        time.sleep(2)
    raise RuntimeError("No measurement result; preserve this attempt")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trial-id", type=trial_id, required=True)
    parser.add_argument("--role", choices=("server", "observer"), required=True)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    if not args.execute:
        print(f"PREVIEW: {args.role} for {args.trial_id}; nothing started.")
        print("Server: prepare -> reset/verify seed -> arm 60 s backup.")
        print("Observer: verify seed -> start observer/relay -> start writer.")
        print("Laptop: separate control file requests ONE reboot after readiness.")
        return 0
    try:
        (server if args.role == "server" else observer)(args.trial_id)
        return 0
    except (OSError, ValueError, KeyError, RuntimeError,
            subprocess.CalledProcessError) as exc:
        print(f"STOP: {exc}. Preserve this attempt; never rerun the same ID.",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
