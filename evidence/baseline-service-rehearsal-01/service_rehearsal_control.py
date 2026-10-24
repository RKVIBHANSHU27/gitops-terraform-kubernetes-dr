"""One baseline Service-selector rehearsal. Preview unless --arm is supplied.

Run on the existing k3s server as ubuntu. Uses the existing scheduler and an
observer status relay through S3. The relay/polling delay is part of this
baseline procedure. This is a rehearsal controller, not the final protocol.
"""

import argparse
import json
import re
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path("/home/ubuntu/gitops-terraform-kubernetes-dr")
TRIAL_ID = "baseline-service-rehearsal-01"
TRIAL = Path("/home/ubuntu/recovery-evidence") / TRIAL_ID
CONTROL = TRIAL / "fault-control"
REVISION = "855a3412883f48306c9cdc10e1be07bf7ced99fa"
BUCKET = "thesis-dr-backups-853377042744-eu-west-1"
BACKUP_KEY = f"backups/{TRIAL_ID}/backup-metadata.json"
STATE_KEY = f"backups/observer/{TRIAL_ID}/control-state.json"
GOOD_SELECTOR = {"app": "dr-test-app"}
FAULT_SELECTOR = {"app": "dr-test-app-rehearsal-fault"}
KUBE = ["sudo", "-n", "k3s", "kubectl", "--request-timeout=15s"]


def now():
    return datetime.now(timezone.utc)


def parse_time(value):
    value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("Timezone is missing")
    return value.astimezone(timezone.utc)


def save(name, value):
    with (CONTROL / name).open("x", encoding="utf-8") as file:
        json.dump(value, file, indent=2)
        file.write("\n")


def command(arguments, timeout=30):
    result = subprocess.run(arguments, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"Command failed ({result.returncode}): {result.stderr.strip()}")
    return result.stdout


def kubectl(*arguments):
    return command(KUBE + list(arguments))


def remote_json(key, filename):
    # Unique trial keys, with S3 version metadata retained at each critical step.
    target = CONTROL / filename
    result = subprocess.run([
        "aws", "s3api", "get-object", "--bucket", BUCKET, "--key", key,
        "--region", "eu-west-1", "--cli-connect-timeout", "5",
        "--cli-read-timeout", "10", str(target)
    ], capture_output=True, text=True, timeout=25)
    if result.returncode:
        if "NoSuchKey" in result.stderr:
            return None
        raise RuntimeError(result.stderr.strip())
    target.with_suffix(".download.json").write_text(result.stdout)
    return json.loads(target.read_text())


def validate_backup(metadata):
    expected_uri = f"s3://{BUCKET}/backups/{TRIAL_ID}/records-backup.sqlite3"
    if metadata.get("backup_uri") != expected_uri:
        raise ValueError("Unexpected backup URI")
    if not re.fullmatch(r"[0-9a-f]{64}", metadata.get("backup_sha256", "")):
        raise ValueError("Invalid backup SHA-256")
    if metadata.get("sqlite_integrity_verified") is not True or metadata.get("s3_download_verified") is not True:
        raise ValueError("Backup verification is incomplete")
    if not metadata.get("s3_version_id") or metadata.get("backup_records", 0) < 1_000_180:
        raise ValueError("Backup version or record count is unexpected")
    return parse_time(metadata["snapshot_finished_at_utc"]) + timedelta(seconds=300)


def ready_reason(state, metadata, current):
    if not state or state.get("trial_id") != TRIAL_ID:
        return "no matching observer status"
    try:
        for field in ("published_at_utc", "latest_ack_at"):
            age = (current - parse_time(state[field])).total_seconds()
            if not -2 <= age <= 20:
                return f"stale or future {field}"
        if not state.get("observer_active") or not state.get("writer_active"):
            return "observer or writer is inactive"
        if state.get("timing") or state.get("first_failure"):
            return "observer already finished or observed a failure before the fault"
        if (state.get("ready") or {}).get("backup_sha256") != metadata["backup_sha256"]:
            return "observer has not verified this backup"
        probe = state.get("last_probe") or {}
        age = (current - parse_time(probe["finished_at_utc"])).total_seconds()
        if probe.get("event") != "healthy" or not -2 <= age <= 20:
            return "no recent healthy probe"
    except (KeyError, TypeError, ValueError, AttributeError):
        return "incomplete observer status"
    return None


def service():
    return json.loads(kubectl("-n", "thesis-dr", "get", "service", "dr-test-app", "-o", "json"))


def baseline_preflight():
    if command(["timedatectl", "show", "--property=NTPSynchronized", "--value"]).strip() != "yes":
        raise RuntimeError("Server clock is not synchronized")
    resources = json.loads(kubectl("-n", "argocd", "get", "applications.argoproj.io,deployments,statefulsets,pods", "-o", "json"))
    apps = [item for item in resources["items"] if item["kind"] == "Application" and item["metadata"]["name"] == "dr-test-app"]
    if len(apps) != 1:
        raise RuntimeError("Expected exactly one dr-test-app ArgoCD Application")
    app = apps[0]
    policy = app["spec"].get("syncPolicy", {}).get("automated", {})
    if policy.get("enabled") is not False or policy.get("selfHeal") is not False:
        raise RuntimeError("ArgoCD automation is not explicitly disabled")
    controllers = [item for item in resources["items"] if item["kind"] in ("Deployment", "StatefulSet")]
    if any(item["spec"].get("replicas", 1) != 0 for item in controllers):
        raise RuntimeError("An ArgoCD component has nonzero desired replicas")
    if any(item["kind"] == "Pod" for item in resources["items"]):
        raise RuntimeError("ArgoCD pods are still present")
    save("argocd-before.json", app)
    save("argocd-resources-before.json", resources)


def restore(original_uid, trigger):
    current = service()
    if current["metadata"]["uid"] != original_uid:
        raise RuntimeError("Service identity changed; refusing to modify a different Service")
    save("repair-requested.json", {"at_utc": now().isoformat(), "trigger": trigger})
    output = kubectl("apply", "-f", str(CONTROL / "desired-service.json"))
    (CONTROL / "repair-output.txt").write_text(output)
    current = service()
    save("service-after-repair.json", current)
    if current["metadata"]["uid"] != original_uid or current["spec"].get("selector") != GOOD_SELECTOR:
        raise RuntimeError("Service restoration was not verified")
    save("repair-result.json", {"at_utc": now().isoformat(), "selector_restored": True, "trigger": trigger})
    print(f"Service selector restored. Trigger: {trigger}. Observer verification is separate.", flush=True)


def inject_and_repair():
    def interrupted(signum, frame):
        raise RuntimeError("Controller interrupted")
    signal.signal(signal.SIGTERM, interrupted)
    metadata = json.loads((CONTROL / "backup-metadata.json").read_text())
    due = validate_backup(metadata)
    baseline_preflight()
    before = service()
    if before["spec"].get("selector") != GOOD_SELECTOR:
        raise RuntimeError("Service selector was already changed; no fault injected")
    save("service-before.json", before)
    state = remote_json(STATE_KEY, "state-before-fault.json")
    reason = ready_reason(state, metadata, now())
    if reason:
        raise RuntimeError("No fault injected: " + reason)
    lateness = (now() - due).total_seconds()
    if not 0 <= lateness <= 5:
        raise RuntimeError(f"Outside the permitted fault deadline: {lateness:.3f}s; no fault injected")
    uid = before["metadata"]["uid"]
    patch = [
        {"op": "test", "path": "/metadata/uid", "value": uid},
        {"op": "test", "path": "/spec/selector", "value": GOOD_SELECTOR},
        {"op": "replace", "path": "/spec/selector", "value": FAULT_SELECTOR},
    ]
    save("fault-requested.json", {"at_utc": now().isoformat(), "scheduled_at_utc": due.isoformat(),
                                 "lateness_seconds": lateness, "patch": patch})
    repaired = False
    repair_started = False
    try:
        changed = json.loads(kubectl("-n", "thesis-dr", "patch", "service", "dr-test-app",
                                    "--type=json", "-p", json.dumps(patch), "-o", "json"))
        save("service-after-fault.json", changed)
        if changed["spec"].get("selector") != FAULT_SELECTOR:
            raise RuntimeError("Fault selector was not confirmed")
        print("Service selector changed; waiting for the observer's failed probe.", flush=True)
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            state = remote_json(STATE_KEY, "state-latest.json")
            if state and state.get("trial_id") == TRIAL_ID and state.get("first_failure"):
                save("repair-trigger.json", {"received_at_utc": now().isoformat(), "state": state})
                repair_started = True
                restore(uid, "observer_first_failed_probe_via_s3")
                repaired = True
                return
            time.sleep(2)
        raise RuntimeError("No observer failure received within 120 seconds")
    finally:
        if not repaired and not repair_started:
            # A timeout/command error must not intentionally leave the Service
            # broken. This fallback is a rehearsal deviation, not a valid timed
            # baseline recovery. Never retry the fault itself.
            restore(uid, "fallback_after_control_error")


def arm():
    CONTROL.mkdir(exist_ok=False)
    desired = command(["git", "-C", str(REPO), "show", REVISION + ":kubernetes/app.yaml"])
    (CONTROL / "desired.yaml").write_text(desired)
    rendered = kubectl("create", "--dry-run=client", "--validate=false", "-f", str(CONTROL / "desired.yaml"), "-o", "json")
    (CONTROL / "expected.json").write_text(rendered)
    sys.path.insert(0, str(REPO / "experiments"))
    from verify_configuration import objects
    services = [item for item in objects(rendered) if item.get("kind") == "Service"]
    if len(services) != 1 or services[0]["metadata"]["name"] != "dr-test-app" or services[0]["metadata"].get("namespace") != "thesis-dr" or services[0]["spec"].get("selector") != GOOD_SELECTOR:
        raise RuntimeError("Unexpected Service in pinned manifest")
    save("desired-service.json", services[0])
    print("Controller armed: waiting for the backup and a ready observer. No fault injected yet.", flush=True)
    deadline = time.monotonic() + 1800
    metadata = None
    while time.monotonic() < deadline:
        if metadata is None:
            metadata = remote_json(BACKUP_KEY, "backup-metadata.json")
        if metadata:
            due = validate_backup(metadata)
            if now() >= due:
                raise RuntimeError("Observer not armed before the fault deadline; no fault injected")
            state = remote_json(STATE_KEY, "state-when-armed.json")
            if ready_reason(state, metadata, now()) is None:
                arguments = [sys.executable, str(REPO / "experiments/run_scheduled_step.py"),
                             "--reference-json", str(CONTROL / "backup-metadata.json"),
                             "--time-field", "snapshot_finished_at_utc", "--delay", "300",
                             "--max-lateness", "5", "--output-dir", str(CONTROL / "schedule"),
                             "--execute", "--", sys.executable, str(Path(__file__).resolve()), "--inject"]
                result = subprocess.run(arguments)
                if result.returncode:
                    raise RuntimeError("Fault/repair controller did not complete normally; inspect retained evidence")
                return
        time.sleep(2)
    raise RuntimeError("No complete prerequisites received within 30 minutes; no fault injected")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--arm", action="store_true")
    mode.add_argument("--inject", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not args.arm and not args.inject:
        print("PREVIEW: baseline-service-rehearsal-01 only. Change Service selector at snapshot finish + 300s; repair after observer failure via S3. No command run.")
        return 0
    try:
        if args.arm:
            arm()
        else:
            inject_and_repair()
        return 0
    except Exception as exc:
        print(f"STOP: {exc}", file=sys.stderr, flush=True)
        if CONTROL.is_dir():
            filename = "inject-error.json" if args.inject else "arm-error.json"
            if not (CONTROL / filename).exists():
                save(filename, {"at_utc": now().isoformat(), "error": str(exc)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
